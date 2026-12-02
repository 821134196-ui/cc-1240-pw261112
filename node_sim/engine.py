"""固定步长节点内存仿真引擎。

每个步长 ``dt`` 内按因果顺序推进：

1. 策略 ``before_tick``：冻结 / 解冻等时间相关动作；
2. 后台回写：``shared_dirty -> shared_clean``，速率受回写带宽限制；
3. 负载流量：未冻结 Pod 的匿名增长与共享脏页生成（受空闲内存门控，
   落实不了的部分计为分配停顿）；
4. 策略 ``after_tick``：回收全部干净页（私有干净页 + 共享干净页）；
5. 关键服务重启 claim 处理：原子落实 ``restart_need``，随后按
   warmup / grace 时间点记录就绪与旧进程退出释放。

每一步都校验内存账本恒等式：

    total == system_reserved + free + Σanon + Σclean_private
             + shared_clean + shared_dirty
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .model import (
    Event,
    PodMetric,
    PodSpec,
    Priority,
    RestartMetric,
    RunResult,
    Scenario,
    Snapshot,
)


EPS = 1e-9


@dataclass
class PodState:
    spec: PodSpec
    anon: float
    clean_private: float
    frozen: bool = False
    frozen_at: Optional[float] = None
    thawed_at: Optional[float] = None
    alloc_stall_s: float = 0.0
    unmet_demand_mib: float = 0.0
    clean_reclaimed_mib: float = 0.0
    peak_anon: float = 0.0


class World:
    """仿真可变状态。"""

    def __init__(self, scen: Scenario):
        self.scen = scen
        self.t: float = 0.0
        self.free: float = 0.0
        self.shared_clean: float = scen.shared_clean_mib
        self.shared_dirty: float = scen.shared_dirty_mib
        self.pods: dict[str, PodState] = {}
        self.events: list[Event] = []
        self.snapshots: list[Snapshot] = []

        self.reclaimed_private: dict[str, float] = {p.name: 0.0 for p in scen.pods}
        self.reclaimed_shared_clean: float = 0.0
        self.wb_written: float = 0.0
        self.modeled_clean_latency_s: float = 0.0
        self.max_identity_err: float = 0.0
        self.wb_complete_logged: bool = False

        # 重启流程
        self.restart_requested: bool = False
        self.claim_granted_at: Optional[float] = None
        self.ready_at: Optional[float] = None
        self.old_released_at: Optional[float] = None
        self.old_released: bool = False

        for spec in scen.pods:
            self.pods[spec.name] = PodState(
                spec=spec,
                anon=spec.anon_mib,
                clean_private=spec.clean_private_mib,
                peak_anon=spec.anon_mib,
            )

        self.free = self._compute_free_from_identity()
        self.initial_inventory = {
            "total_mib": scen.total_mib,
            "system_reserved_mib": scen.system_reserved_mib,
            "free_mib": self.free,
            "anon_total_mib": sum(p.anon for p in self.pods.values()),
            "clean_private_total_mib": sum(
                p.clean_private for p in self.pods.values()
            ),
            "shared_clean_mib": self.shared_clean,
            "shared_dirty_mib": self.shared_dirty,
            "clean_total_mib": (
                sum(p.clean_private for p in self.pods.values())
                + self.shared_clean
            ),
            "cache_total_mib": (
                sum(p.clean_private for p in self.pods.values())
                + self.shared_clean
                + self.shared_dirty
            ),
        }

    def _compute_free_from_identity(self) -> float:
        scen = self.scen
        occupied = (
            scen.system_reserved_mib
            + sum(p.anon for p in self.pods.values())
            + sum(p.clean_private for p in self.pods.values())
            + self.shared_clean
            + self.shared_dirty
        )
        return scen.total_mib - occupied

    def log(self, t: float, kind: str, message: str, **data) -> None:
        self.events.append(Event(t=round(t, 6), kind=kind, message=message, data=data))

    def identity_error(self) -> float:
        accounted = (
            self.scen.system_reserved_mib
            + self.free
            + sum(p.anon for p in self.pods.values())
            + sum(p.clean_private for p in self.pods.values())
            + self.shared_clean
            + self.shared_dirty
        )
        return abs(accounted - self.scen.total_mib)

    def clean_total(self) -> float:
        return sum(p.clean_private for p in self.pods.values()) + self.shared_clean

    def anon_total(self) -> float:
        return sum(p.anon for p in self.pods.values())

    def record_snapshot(self, t: float) -> None:
        err = self.identity_error()
        self.max_identity_err = max(self.max_identity_err, err)
        clean_private = sum(p.clean_private for p in self.pods.values())
        clean_total = clean_private + self.shared_clean
        self.snapshots.append(
            Snapshot(
                t=round(t, 6),
                free_mib=round(self.free, 6),
                anon_total_mib=round(self.anon_total(), 6),
                clean_private_total_mib=round(clean_private, 6),
                shared_clean_mib=round(self.shared_clean, 6),
                shared_dirty_mib=round(self.shared_dirty, 6),
                liquid_mib=round(self.free + clean_total, 6),
                cache_total_mib=round(clean_total + self.shared_dirty, 6),
                pod_anon={name: round(p.anon, 6) for name, p in self.pods.items()},
                pod_frozen={name: p.frozen for name, p in self.pods.items()},
            )
        )


def reclaim_all_clean(world: World, *, reason: str = "pressure") -> tuple[float, float]:
    """回收全部干净页（私有 + 共享干净）。

    共享干净页只在 ``world.shared_clean`` 这一个账本上扣减一次——
    即使它被多个 Pod 共同映射，也绝不按消费者重复回收。

    返回 ``(本次回收的私有干净页 MiB, 本次回收的共享干净页 MiB)``。
    """
    private_freed = 0.0
    for ps in world.pods.values():
        amount = ps.clean_private
        if amount > EPS:
            ps.clean_private = 0.0
            ps.clean_reclaimed_mib += amount
            world.reclaimed_private[ps.spec.name] += amount
            world.free += amount
            private_freed += amount

    shared_freed = world.shared_clean
    if shared_freed > EPS:
        world.shared_clean = 0.0
        world.reclaimed_shared_clean += shared_freed
        world.free += shared_freed

    total_freed = private_freed + shared_freed
    world.modeled_clean_latency_s += (
        total_freed * world.scen.clean_reclaim_latency_s_per_mib
    )
    return private_freed, shared_freed


def freeze_low_pods(world: World) -> list[str]:
    """冻结所有可冻结的低优先级 Pod（cgroup freezer 语义）。

    冻结只停止调度/分配/写盘，**不释放任何匿名内存**。
    """
    frozen_names: list[str] = []
    for ps in world.pods.values():
        if (
            ps.spec.priority.value == "low"
            and ps.spec.freezeable
            and not ps.frozen
        ):
            ps.frozen = True
            ps.frozen_at = 0.0
            frozen_names.append(ps.spec.name)
    return frozen_names


def thaw_frozen_pods(world: World, t: float) -> list[str]:
    """解冻全部被冻结的 Pod。"""
    thawed: list[str] = []
    for ps in world.pods.values():
        if ps.frozen:
            ps.frozen = False
            ps.thawed_at = t
            thawed.append(ps.spec.name)
    return thawed


class Engine:
    """按策略运行一个场景，产出 :class:`RunResult`。"""

    def __init__(self, scen: Scenario, strategy):
        self.scen = scen
        self.strategy = strategy

    def run(self) -> RunResult:
        from .metrics import verify_run

        scen = self.scen
        world = World(scen)

        core = scen.pod(scen.restart_pod)
        world.restart_requested = True

        # ---- t=0  onset 事件：后台回写与重启同到 ----
        world.log(
            0.0,
            "pressure.onset",
            f"压力到达：{scen.shared_dirty_mib:.0f} MiB 共享脏页正在后台回写"
            f"（带宽 {scen.wb_rate_mib_s:.0f} MiB/s），低优先级突发负载启动",
            shared_dirty_mib=scen.shared_dirty_mib,
            wb_rate_mib_s=scen.wb_rate_mib_s,
        )
        world.log(
            0.0,
            "restart.request",
            f"关键服务 {core.name} 收到重启请求：新进程需落实 "
            f"{scen.restart_need_mib:.0f} MiB，旧进程 {core.anon_mib:.0f} MiB "
            f"在 {scen.warmup_s + scen.grace_s:.1f}s 重叠窗口内仍驻留",
            need_mib=scen.restart_need_mib,
            old_anon_mib=core.anon_mib,
        )

        # t=0 基线快照（策略动作之前）
        world.record_snapshot(0.0)

        # ---- 策略在 t=0 的首个动作（回收 / 先冻结再回收）----
        self.strategy.initial_action(world)

        steps = max(1, int(round(scen.horizon_s / scen.dt_s)))
        for i in range(steps):
            t0 = i * scen.dt_s
            t1 = (i + 1) * scen.dt_s
            dt = scen.dt_s
            world.t = t0

            # 1) 策略区间起始动作（解冻判定等）
            self.strategy.before_tick(world, dt)

            # 2) 后台回写：dirty -> clean
            wb = min(world.shared_dirty, scen.wb_rate_mib_s * dt)
            if wb > EPS:
                world.shared_dirty -= wb
                world.shared_clean += wb
                world.wb_written += wb
            if not world.wb_complete_logged and world.shared_dirty <= EPS:
                world.wb_complete_logged = True
                world.log(
                    t1,
                    "writeback.backlog_drained",
                    f"t=0 存量共享脏页积压排空，累计回写 {world.wb_written:.1f} MiB"
                    f"（压力期新产生的脏页继续按带宽回写）",
                    wb_written_mib=round(world.wb_written, 3),
                )

            # 3) 负载流量（冻结 Pod 完全静止）
            burst = t0 < scen.pressure_end_s
            for ps in world.pods.values():
                if ps.frozen:
                    continue
                spec = ps.spec
                a_rate = spec.anon_growth_burst if burst else spec.anon_growth_baseline
                a_demand = a_rate * dt
                if spec.anon_cap_mib is not None:
                    a_demand = min(a_demand, max(0.0, spec.anon_cap_mib - ps.anon))
                a_got = min(a_demand, max(world.free, 0.0))
                if a_got > EPS:
                    ps.anon += a_got
                    world.free -= a_got
                    ps.peak_anon = max(ps.peak_anon, ps.anon)
                a_unmet = a_demand - a_got
                if a_unmet > 1e-9:
                    ps.alloc_stall_s += dt
                    ps.unmet_demand_mib += a_unmet

                d_rate = spec.dirty_gen_burst if burst else spec.dirty_gen_baseline
                d_gen = d_rate * dt
                d_got = min(d_gen, max(world.free, 0.0))
                if d_got > EPS:
                    world.free -= d_got
                    world.shared_dirty += d_got
                d_unmet = d_gen - d_got
                if d_unmet > 1e-9:
                    ps.alloc_stall_s += dt
                    ps.unmet_demand_mib += d_unmet

            # 4) 策略区间末回收（两种策略共用同一回收流水线）
            self.strategy.after_tick(world, dt)

            # 记录“回收后、重启 claim 前”的决策时刻快照：
            # 此时的 liquid/free 正是重启 claim 判定所依据的流动性。
            world.record_snapshot(t1)

            # 5) 关键服务重启 claim
            if world.claim_granted_at is None:
                if world.free + EPS >= scen.restart_need_mib:
                    world.free -= scen.restart_need_mib
                    core_state = world.pods[scen.restart_pod]
                    core_state.anon += scen.restart_need_mib
                    core_state.peak_anon = max(
                        core_state.peak_anon, core_state.anon
                    )
                    world.claim_granted_at = t1
                    world.log(
                        t1,
                        "restart.memory_granted",
                        f"{core.name} 新进程的 {scen.restart_need_mib:.0f} MiB "
                        f"突发内存落实，内存等待（停顿）{t1:.2f}s",
                        stall_s=round(t1, 3),
                    )
            if world.claim_granted_at is not None:
                ready_at = world.claim_granted_at + scen.warmup_s
                if world.ready_at is None and t1 + EPS >= ready_at:
                    world.ready_at = ready_at
                    world.log(
                        ready_at,
                        "restart.ready",
                        f"关键服务 {core.name} 新进程预热完成、恢复服务"
                        f"（恢复时刻 {ready_at:.2f}s）",
                        ready_at_s=round(ready_at, 3),
                    )
                release_at = (
                    world.claim_granted_at + scen.warmup_s + scen.grace_s
                )
                if not world.old_released and t1 + EPS >= release_at:
                    old_anon = core.anon_mib
                    core_state = world.pods[scen.restart_pod]
                    core_state.anon -= old_anon
                    world.free += old_anon
                    world.old_released = True
                    world.old_released_at = release_at
                    world.log(
                        release_at,
                        "restart.old_process_exited",
                        f"旧 {core.name} 进程退出，释放匿名内存 {old_anon:.0f} MiB"
                        f"（该部分只能随进程退出回收）",
                        released_mib=old_anon,
                    )

            world.t = t1

        # ---- 汇总 Pod 指标 ----
        pod_metrics: list[PodMetric] = []
        for spec in scen.pods:
            ps = world.pods[spec.name]
            if spec.priority is Priority.CRITICAL:
                qos = "Guaranteed"
            elif spec.limit_mib is not None and abs(spec.limit_mib - spec.floor_mib) < EPS:
                qos = "Guaranteed"
            elif spec.priority is Priority.LOW:
                qos = "Burstable/BestEffort"
            else:
                qos = "Burstable"
            freeze_span = 0.0
            if ps.frozen_at is not None:
                end = ps.thawed_at if ps.thawed_at is not None else scen.horizon_s
                freeze_span = max(0.0, end - ps.frozen_at)
            pod_metrics.append(
                PodMetric(
                    name=spec.name,
                    role=spec.role,
                    priority=spec.priority.value,
                    qos=qos,
                    floor_mib=spec.floor_mib,
                    limit_mib=spec.limit_mib,
                    anon_initial_mib=spec.anon_mib,
                    anon_peak_mib=ps.peak_anon,
                    anon_final_mib=ps.anon,
                    over_floor_peak_mib=max(0.0, ps.peak_anon - spec.floor_mib),
                    clean_private_initial_mib=spec.clean_private_mib,
                    clean_reclaimed_mib=ps.clean_reclaimed_mib,
                    frozen=ps.frozen_at is not None,
                    frozen_at_s=ps.frozen_at,
                    thawed_at_s=ps.thawed_at,
                    freeze_span_s=freeze_span,
                    alloc_stall_s=ps.alloc_stall_s,
                    unmet_demand_mib=ps.unmet_demand_mib,
                )
            )

        grant = world.claim_granted_at
        stall = grant  # 请求时刻为 0
        ready = world.ready_at
        restart = RestartMetric(
            pod=scen.restart_pod,
            need_mib=scen.restart_need_mib,
            old_anon_mib=core.anon_mib,
            requested_at_s=0.0,
            granted_at_s=grant,
            stall_s=stall,
            ready_at_s=ready,
            recovery_s=ready,
            old_released_at_s=world.old_released_at,
            deadline_s=scen.restart_slo_s,
            deadline_met=(None if grant is None else grant <= scen.restart_slo_s + EPS),
            completed=ready is not None and grant is not None,
        )

        inv = world.initial_inventory
        reclaimable_clean = inv["clean_total_mib"]
        reclaimable_dirty = scen.shared_dirty_mib
        reclaimable_cache = reclaimable_clean + reclaimable_dirty
        exit_only = inv["anon_total_mib"]
        overstatement = max(
            0.0,
            (scen.shared_clean_mib + scen.shared_dirty_mib)
            * (scen.shared_consumers - 1),
        )

        result = RunResult(
            scenario_key=scen.key,
            scenario_title=scen.title,
            strategy=self.strategy.kind.value,
            strategy_label=self.strategy.label,
            snapshots=world.snapshots,
            events=world.events,
            pods=pod_metrics,
            restart=restart,
            checks=[],
            inventory=inv,
            reclaimable_clean_mib=reclaimable_clean,
            reclaimable_dirty_shared_mib=reclaimable_dirty,
            reclaimable_cache_total_mib=reclaimable_cache,
            exit_only_anon_mib=exit_only,
            double_count_overstatement_mib=overstatement,
            reclaimed_clean_private_mib=sum(world.reclaimed_private.values()),
            reclaimed_clean_shared_mib=world.reclaimed_shared_clean,
            wb_written_mib=world.wb_written,
            modeled_clean_reclaim_latency_s=world.modeled_clean_latency_s,
            max_identity_err_mib=world.max_identity_err,
            elapsed_sim_s=scen.horizon_s,
        )
        result.checks = verify_run(scen, result, world=world)
        return result
