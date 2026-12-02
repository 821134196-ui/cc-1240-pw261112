"""两种响应策略。

两者共用引擎里同一套回写 / 回收流水线，唯一区别是 t=0 的首个动作与
压力期内是否冻结低优先级容器——这样对比能干净地隔离“先冻结”的效果。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from .model import PolicyKind
from .engine import freeze_low_pods, reclaim_all_clean, thaw_frozen_pods

if TYPE_CHECKING:
    from .engine import World
    from .model import Scenario


class Policy(Protocol):
    kind: PolicyKind
    label: str

    def initial_action(self, world: "World") -> None: ...
    def before_tick(self, world: "World", dt: float) -> None: ...
    def after_tick(self, world: "World", dt: float) -> None: ...


class _BasePolicy:
    kind: PolicyKind
    label: str

    def after_tick(self, world: "World", dt: float) -> None:
        # 每个步长把回写新变成的干净页以及任何干净缓存回收掉
        reclaim_all_clean(world, reason="tick_reclaim")


class ReclaimFirstPolicy(_BasePolicy):
    """先回收：立即丢弃全部干净缓存；不冻结任何容器。

    低优先级负载在整个压力窗口继续分配匿名内存、生成共享脏页，
    回收出来的流动性可能被运行中的负载立刻重新吃掉。
    """

    kind = PolicyKind.RECLAIM_FIRST
    label = "先回收（reclaim-first）"

    def initial_action(self, world: "World") -> None:
        private_freed, shared_freed = reclaim_all_clean(
            world, reason="initial_reclaim"
        )
        total = private_freed + shared_freed
        world.log(
            0.0,
            "reclaim.clean",
            f"策略【先回收】：t=0 立即回收干净缓存 {total:.1f} MiB"
            f"（私有干净页 {private_freed:.1f} + 共享干净页 {shared_freed:.1f}，"
            f"共享账本只扣一次）",
            reclaimed_private_mib=round(private_freed, 3),
            reclaimed_shared_mib=round(shared_freed, 3),
        )

    def before_tick(self, world: "World", dt: float) -> None:
        # 回收优先策略不做冻结/解冻
        return None


class FreezeFirstPolicy(_BasePolicy):
    """先冻结：t=0 先冻结低优先级容器，再回收干净缓存。

    冻结后低优先级容器停止匿名增长与脏页生成（其匿名内存仍保留、
    不计入可回收量）；现有共享脏页由后台回写按原带宽排空。
    压力结束 + 冷却 + 空闲余量达标后统一解冻。
    """

    kind = PolicyKind.FREEZE_FIRST
    label = "先冻结低优先级容器（freeze-first）"

    def initial_action(self, world: "World") -> None:
        names = freeze_low_pods(world)
        if names:
            world.log(
                0.0,
                "freeze.apply",
                f"策略【先冻结】：通过 cgroup freezer 冻结低优先级容器 "
                f"{', '.join(names)}；冻结不释放其匿名内存，仅停止调度与写入",
                frozen=names,
            )
        private_freed, shared_freed = reclaim_all_clean(
            world, reason="initial_reclaim_after_freeze"
        )
        total = private_freed + shared_freed
        world.log(
            0.0,
            "reclaim.clean",
            f"冻结后随即回收干净缓存 {total:.1f} MiB"
            f"（私有 {private_freed:.1f} + 共享 {shared_freed:.1f}）；"
            f"低优先级负载已停止，回收出的余量不会被立刻重新消耗",
            reclaimed_private_mib=round(private_freed, 3),
            reclaimed_shared_mib=round(shared_freed, 3),
        )

    def before_tick(self, world: "World", dt: float) -> None:
        scen: "Scenario" = world.scen
        if not any(ps.frozen for ps in world.pods.values()):
            return
        thaw_time = scen.pressure_end_s + scen.thaw_cooldown_s
        if world.t + 1e-9 >= thaw_time and world.free + 1e-9 >= scen.thaw_min_free_mib:
            names = thaw_frozen_pods(world, world.t)
            world.log(
                world.t,
                "freeze.thaw",
                f"压力已于 {scen.pressure_end_s:.0f}s 消退，冷却 "
                f"{scen.thaw_cooldown_s:.0f}s 且空闲 {world.free:.1f} MiB "
                f"≥ 解冻阈值 {scen.thaw_min_free_mib:.0f} MiB，解冻 "
                f"{', '.join(names)}",
                thawed=names,
                free_mib=round(world.free, 3),
            )


def build_policy(kind: str | PolicyKind) -> Policy:
    if isinstance(kind, PolicyKind):
        kind = kind.value
    if kind == PolicyKind.RECLAIM_FIRST.value:
        return ReclaimFirstPolicy()
    if kind == PolicyKind.FREEZE_FIRST.value:
        return FreezeFirstPolicy()
    raise KeyError(f"未知策略 {kind!r}，可选：reclaim_first / freeze_first")
