"""内置场景。

``CANONICAL`` 是题目要求的主场景：t=0 同一时刻发生
1. 共享脏页的后台回写仍在进行（340 MiB 共享脏页，52 MiB/s 写出）；
2. 关键服务 ``core`` 发起重启，新进程需要 300 MiB 突发内存，
   旧进程 240 MiB 在预热/宽限期内仍驻留（滚动/优雅重启重叠窗口）；
3. 两个低优先级批量容器在 14s 压力窗口内持续增长匿名内存并写共享卷。

数字经过配平：t=0 节点空闲 46 MiB、可立即回收干净缓存 170 MiB
（含 140 MiB 多容器共享干净页，只算一份），即时流动性 216 MiB，
重启缺口 84 MiB 必须由回写流水线补齐。两种策略的差异因此可被精确核对。
"""

from __future__ import annotations

from .model import PodSpec, Priority, Scenario


def _canonical_pods() -> tuple[PodSpec, ...]:
    return (
        PodSpec(
            name="core",
            role="关键服务 API（重启保护对象）",
            priority=Priority.CRITICAL,
            floor_mib=384.0,
            limit_mib=640.0,
            anon_mib=240.0,
            clean_private_mib=10.0,
            freezeable=False,
            # 关键服务自身没有突发负载曲线；重启流程由引擎事件驱动
        ),
        PodSpec(
            name="indexer",
            role="低优先级批量索引（共享卷消费者 A）",
            priority=Priority.LOW,
            floor_mib=160.0,
            limit_mib=320.0,
            anon_mib=170.0,
            clean_private_mib=8.0,
            freezeable=True,
            anon_growth_burst=18.0,
            anon_growth_baseline=0.5,
            anon_cap_mib=260.0,
            dirty_gen_burst=15.0,
            dirty_gen_baseline=1.5,
            shared_consumer=True,
        ),
        PodSpec(
            name="processor",
            role="低优先级数据处理（共享卷消费者 B）",
            priority=Priority.LOW,
            floor_mib=144.0,
            limit_mib=288.0,
            anon_mib=150.0,
            clean_private_mib=8.0,
            freezeable=True,
            anon_growth_burst=12.0,
            anon_growth_baseline=0.5,
            anon_cap_mib=222.0,
            dirty_gen_burst=11.0,
            dirty_gen_baseline=1.5,
            shared_consumer=True,
        ),
        PodSpec(
            name="monitor",
            role="监控 DaemonSet（普通优先级）",
            priority=Priority.NORMAL,
            floor_mib=64.0,
            limit_mib=128.0,
            anon_mib=60.0,
            clean_private_mib=4.0,
            freezeable=False,
            anon_growth_burst=1.0,
            anon_growth_baseline=0.2,
            anon_cap_mib=70.0,
        ),
    )


CANONICAL = Scenario(
    key="canonical",
    title="后台回写 × 关键服务重启 同时到达",
    description=(
        "1240 MiB 节点；t=0 共享脏页 340 MiB 正在以 52 MiB/s 后台回写；"
        "core 重启需 300 MiB 突发且旧进程 240 MiB 重叠驻留；"
        "两个低优先级容器在 14s 窗口内持续分配并写共享卷。"
    ),
    total_mib=1240.0,
    system_reserved_mib=64.0,
    dt_s=0.1,
    horizon_s=22.0,
    pressure_end_s=14.0,
    wb_rate_mib_s=52.0,
    shared_clean_mib=140.0,
    shared_dirty_mib=340.0,
    shared_consumers=2,
    restart_pod="core",
    restart_need_mib=300.0,
    warmup_s=1.2,
    grace_s=0.6,
    restart_slo_s=12.0,
    thaw_cooldown_s=2.0,
    thaw_min_free_mib=100.0,
    pods=_canonical_pods(),
)


def _tight_pods() -> tuple[PodSpec, ...]:
    """加压变体：低优先级争抢更猛、回写带宽更低。

    用于展示“只回收不冻结”会让关键重启越过 SLO（约 14.5s > 12s），
    而冻结优先策略因切断争抢仍在约 2s 内落实内存。
    """
    base = _canonical_pods()
    adjusted = []
    for p in base:
        if p.name == "indexer":
            adjusted.append(
                PodSpec(
                    name=p.name, role=p.role, priority=p.priority,
                    floor_mib=p.floor_mib, limit_mib=p.limit_mib,
                    anon_mib=p.anon_mib, clean_private_mib=p.clean_private_mib,
                    freezeable=p.freezeable,
                    anon_growth_burst=16.0, anon_growth_baseline=p.anon_growth_baseline,
                    anon_cap_mib=260.0,
                    dirty_gen_burst=14.0, dirty_gen_baseline=p.dirty_gen_baseline,
                    shared_consumer=p.shared_consumer,
                )
            )
        elif p.name == "processor":
            adjusted.append(
                PodSpec(
                    name=p.name, role=p.role, priority=p.priority,
                    floor_mib=p.floor_mib, limit_mib=p.limit_mib,
                    anon_mib=p.anon_mib, clean_private_mib=p.clean_private_mib,
                    freezeable=p.freezeable,
                    anon_growth_burst=10.0, anon_growth_baseline=p.anon_growth_baseline,
                    anon_cap_mib=222.0,
                    dirty_gen_burst=12.0, dirty_gen_baseline=p.dirty_gen_baseline,
                    shared_consumer=p.shared_consumer,
                )
            )
        elif p.name == "monitor":
            adjusted.append(
                PodSpec(
                    name=p.name, role=p.role, priority=p.priority,
                    floor_mib=p.floor_mib, limit_mib=p.limit_mib,
                    anon_mib=p.anon_mib, clean_private_mib=p.clean_private_mib,
                    freezeable=p.freezeable,
                    anon_growth_burst=1.0, anon_growth_baseline=p.anon_growth_baseline,
                    anon_cap_mib=p.anon_cap_mib,
                )
            )
        else:
            adjusted.append(p)
    return tuple(adjusted)


TIGHT = Scenario(
    key="tight",
    title="加压场景：更强争抢 + 更慢回写",
    description=(
        "与 canonical 同构，但回写带宽 44 MiB/s、低优先级脏页生成 26 MiB/s、"
        "匿名增长更靠前；用于核对两种策略在保底 SLO 上的分化。"
    ),
    total_mib=1240.0,
    system_reserved_mib=64.0,
    dt_s=0.1,
    horizon_s=22.0,
    pressure_end_s=14.0,
    wb_rate_mib_s=44.0,
    shared_clean_mib=140.0,
    shared_dirty_mib=340.0,
    shared_consumers=2,
    restart_pod="core",
    restart_need_mib=300.0,
    warmup_s=1.2,
    grace_s=0.6,
    restart_slo_s=12.0,
    thaw_cooldown_s=2.0,
    thaw_min_free_mib=100.0,
    pods=_tight_pods(),
)


SCENARIOS: dict[str, Scenario] = {
    CANONICAL.key: CANONICAL,
    TIGHT.key: TIGHT,
}


def get_scenario(key: str) -> Scenario:
    if key not in SCENARIOS:
        raise KeyError(f"未知场景 {key!r}，可选：{', '.join(SCENARIOS)}")
    return SCENARIOS[key]
