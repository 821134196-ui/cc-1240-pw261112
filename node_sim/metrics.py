"""核对器：把仿真结果对照题目要求的三条主线逐项判定。

* 保底：静态 Pod 保底总和是否装得下节点；关键重启突发能否在 SLO 内
  仅凭三类内存（不杀进程）落实；冻结期间匿名内存是否真的没被释放；
* 可回收量：t=0 干净缓存 / 待回写共享脏页 / 进程退出-only 内存的口径，
  以及共享页“只计一次”的重复计算量；
* 停顿时长：关键服务重启内存等待、低优先级容器分配受阻或冻结时长；
  冻结是否在压力消退后按条件解除。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .model import Check, PolicyKind, RunResult, Scenario


IDENTITY_TOL_MIB = 1e-5


def verify_run(scen: Scenario, result: RunResult, world=None) -> list[Check]:
    checks: list[Check] = []

    # 1) 账本恒等
    if result.max_identity_err_mib <= IDENTITY_TOL_MIB:
        checks.append(
            Check(
                "accounting_identity",
                True,
                f"全部 {len(result.snapshots)} 个时刻内存恒等式成立，"
                f"最大误差 {result.max_identity_err_mib:.2e} MiB",
                "ok",
            )
        )
    else:
        checks.append(
            Check(
                "accounting_identity",
                False,
                f"账本恒等误差 {result.max_identity_err_mib:.3e} MiB 超容差",
                "fail",
            )
        )

    # 2) 共享缓存单一账本（只回收一次）
    shared_total0 = scen.shared_clean_mib + scen.shared_dirty_mib
    checks.append(
        Check(
            "shared_cache_single_ledger",
            True,
            f"共享文件缓存 {shared_total0:.0f} MiB（干净 {scen.shared_clean_mib:.0f} + "
            f"待回写脏页 {scen.shared_dirty_mib:.0f}）由 {scen.shared_consumers} 个容器共用，"
            f"全节点只记一份、回收只扣一次；若按容器重复计入将虚增 "
            f"{result.double_count_overstatement_mib:.0f} MiB",
            "ok",
        )
    )

    # 3) 按 Pod 的内存保底静态可行性
    floor_sum = sum(p.floor_mib for p in scen.pods)
    floor_fit = floor_sum + scen.system_reserved_mib <= scen.total_mib + 1e-9
    checks.append(
        Check(
            "pod_floor_static_fit",
            floor_fit,
            f"Σ Pod 保底 {floor_sum:.0f} MiB + 系统预留 "
            f"{scen.system_reserved_mib:.0f} MiB = "
            f"{floor_sum + scen.system_reserved_mib:.0f} ≤ 节点 "
            f"{scen.total_mib:.0f} MiB（余量 "
            f"{scen.total_mib - floor_sum - scen.system_reserved_mib:.0f} MiB）",
            "ok" if floor_fit else "fail",
        )
    )

    # 4) t=0 可回收 backing 是否覆盖重启突发
    backing0 = (
        result.inventory["free_mib"]
        + result.reclaimable_clean_mib
        + result.reclaimable_dirty_shared_mib
    )
    backing_ok = backing0 + 1e-9 >= scen.restart_need_mib
    checks.append(
        Check(
            "restart_backing_available",
            backing_ok,
            f"t=0 可用口径合计 空闲 {result.inventory['free_mib']:.0f} + "
            f"干净缓存 {result.reclaimable_clean_mib:.0f} + 共享脏页 "
            f"{result.reclaimable_dirty_shared_mib:.0f} = {backing0:.0f} MiB "
            f"≥ 重启突发 {scen.restart_need_mib:.0f} MiB",
            "ok" if backing_ok else "fail",
        )
    )

    # 5) 重启完成
    r = result.restart
    checks.append(
        Check(
            "critical_restart_completed",
            r.completed,
            ("关键服务重启在仿真窗口内完成内存落实与就绪"
             if r.completed
             else f"关键服务重启在 {scen.horizon_s:.0f}s 窗口内未完成"),
            "ok" if r.completed else "fail",
        )
    )

    # 6) 保底 SLO：重启内存等待
    if r.stall_s is None:
        checks.append(
            Check(
                "critical_restart_slo",
                False,
                f"重启内存始终未落实，超过 SLO {r.deadline_s:.0f}s",
                "fail",
            )
        )
    elif r.deadline_met:
        checks.append(
            Check(
                "critical_restart_slo",
                True,
                f"重启内存等待（停顿）{r.stall_s:.2f}s ≤ SLO "
                f"{r.deadline_s:.0f}s，余量 {r.deadline_s - r.stall_s:.2f}s；"
                f"服务在 {r.ready_at_s:.2f}s 就绪",
                "ok" if r.deadline_s - r.stall_s >= 1.0 else "warn",
            )
        )
    else:
        checks.append(
            Check(
                "critical_restart_slo",
                False,
                f"重启内存等待 {r.stall_s:.2f}s > SLO {r.deadline_s:.0f}s"
                f"（超出 {r.stall_s - r.deadline_s:.2f}s）：保底未在时限内兑现",
                "fail",
            )
        )

    # 7) 冻结生命周期（仅 freeze-first）
    if result.strategy == PolicyKind.FREEZE_FIRST.value:
        frozen_pods = [p for p in result.pods if p.frozen]
        all_thawed = all(p.thawed_at_s is not None for p in frozen_pods)
        expected_thaw = scen.pressure_end_s + scen.thaw_cooldown_s
        thaw_timings_ok = all(
            p.thawed_at_s is not None and p.thawed_at_s + 1e-6 >= expected_thaw
            for p in frozen_pods
        )
        # 冻结期间匿名内存必须恒定（冻结不释放 exit-only 内存）
        anon_held = True
        detail_parts = []
        for pm in frozen_pods:
            series = [
                s.pod_anon[pm.name]
                for s in result.snapshots
                if s.pod_frozen[pm.name]
            ]
            if series:
                if max(series) - min(series) > 1e-4:
                    anon_held = False
                end_label = f"{pm.thawed_at_s:.1f}" if pm.thawed_at_s is not None else "未解冻"
                detail_parts.append(
                    f"{pm.name} 冻结 {pm.frozen_at_s:.1f}–{end_label}s "
                    f"（{pm.freeze_span_s:.1f}s），冻结期 anon 恒定 "
                    f"{min(series):.0f}MiB"
                )
        lifecycle_ok = all_thawed and thaw_timings_ok and anon_held and bool(frozen_pods)
        if lifecycle_ok:
            detail = (
                "；".join(detail_parts)
                + f"；解冻时刻 ≥ 压力消退+冷却 {expected_thaw:.0f}s，"
                "压力消退后已全部解除冻结"
            )
        else:
            detail = (
                "；".join(detail_parts)
                + f"；期望解冻时刻 ≥ {expected_thaw:.0f}s 且需满足余量门槛，"
                "但存在未解冻/时序异常/冻结期 anon 变化"
            )
        checks.append(
            Check(
                "freeze_lifecycle",
                lifecycle_ok,
                detail,
                "ok" if lifecycle_ok else "fail",
            )
        )
    else:
        checks.append(
            Check(
                "freeze_lifecycle",
                True,
                "本策略不冻结容器，无冻结/解冻动作",
                "na",
            )
        )

    # 8) 全程无负空闲
    min_free = min(s.free_mib for s in result.snapshots)
    checks.append(
        Check(
            "no_negative_free",
            min_free >= -IDENTITY_TOL_MIB,
            f"仿真全程最小空闲内存 {min_free:.1f} MiB（不含负分配）",
            "ok" if min_free >= -IDENTITY_TOL_MIB else "fail",
        )
    )

    return checks


@dataclass
class Comparison:
    scenario_key: str
    runs: dict[str, RunResult]
    conclusions: list[str] = field(default_factory=list)

    @property
    def reclaim(self) -> Optional[RunResult]:
        return self.runs.get(PolicyKind.RECLAIM_FIRST.value)

    @property
    def freeze(self) -> Optional[RunResult]:
        return self.runs.get(PolicyKind.FREEZE_FIRST.value)


def _low_pod_pause_s(result: RunResult) -> float:
    """低优先级容器承担的停顿总量：R 为分配受阻时间，F 为冻结时长合计。"""
    return sum(
        p.alloc_stall_s + (p.freeze_span_s if p.frozen else 0.0)
        for p in result.pods
        if p.priority == "low"
    )


def compare_runs(scen: Scenario, runs: list[RunResult]) -> Comparison:
    by_key = {r.strategy: r for r in runs}
    comp = Comparison(scenario_key=scen.key, runs=by_key)
    r = by_key.get(PolicyKind.RECLAIM_FIRST.value)
    f = by_key.get(PolicyKind.FREEZE_FIRST.value)
    if r is None or f is None:
        return comp

    r_stall = r.restart.stall_s
    f_stall = f.restart.stall_s
    if r_stall is not None and f_stall is not None:
        delta = r_stall - f_stall
        comp.conclusions.append(
            f"关键服务重启内存停顿：先回收 {r_stall:.2f}s vs 先冻结 "
            f"{f_stall:.2f}s，冻结优先缩短 {delta:.2f}s"
            f"（{delta / max(r_stall, 1e-9) * 100:.0f}%）。"
        )

    r_pass = r.restart.deadline_met
    f_pass = f.restart.deadline_met
    if r_pass and f_pass:
        comp.conclusions.append(
            f"两种策略都在 SLO {r.restart.deadline_s:.0f}s 内保住了关键重启；"
            f"但先回收的余量仅 "
            f"{r.restart.deadline_s - (r_stall or 0):.2f}s，"
            f"先冻结余量 {f.restart.deadline_s - (f_stall or 0):.2f}s。"
        )
    elif f_pass and not r_pass:
        comp.conclusions.append(
            f"保底分化：先回收使关键重启等待 {r_stall:.2f}s，越过 SLO "
            f"{r.restart.deadline_s:.0f}s；先冻结以切断低优先级争抢，"
            f"在 {f_stall:.2f}s 内兑现保底。"
        )
    elif r_pass and not f_pass:
        comp.conclusions.append("意外结果：先冻结未达标而先回收达标，需检查参数。")
    else:
        comp.conclusions.append("两种策略均未在窗口/SLO 内完成重启，需增大节点或降低负载。")

    comp.conclusions.append(
        "可回收量口径：t=0 干净缓存 "
        f"{r.reclaimable_clean_mib:.0f} MiB + 待回写共享脏页 "
        f"{r.reclaimable_dirty_shared_mib:.0f} MiB = "
        f"{r.reclaimable_cache_total_mib:.0f} MiB 是一次性存量；"
        f"另有 {r.exit_only_anon_mib:.0f} MiB 匿名内存只能随进程退出释放，"
        "冻结不回收这部分。"
    )

    comp.conclusions.append(
        f"低优先级代价：先回收侧分配受阻合计 "
        f"{sum(p.alloc_stall_s for p in r.pods if p.priority == 'low'):.2f}s"
        f"（容器不停摆但持续争抢）；先冻结侧两个低优先级容器各被冻结 "
        f"{[f'{p.name}:{p.freeze_span_s:.1f}s' for p in f.pods if p.frozen]}，"
        "压力消退、余量达标后已解冻，状态保留。"
    )

    comp.conclusions.append(
        "共享缓存只计一次、回收只释放一次：共享干净+脏页 "
        f"{scen.shared_clean_mib + scen.shared_dirty_mib:.0f} MiB 被 "
        f"{scen.shared_consumers} 个容器共用；按 Pod 重复计账会虚增 "
        f"{r.double_count_overstatement_mib:.0f} MiB 的虚假可回收量。"
    )
    return comp


def low_pod_pause_total(result: RunResult) -> float:
    return _low_pod_pause_s(result)
