"""数据模型：场景、Pod 规格、仿真状态快照与结果结构。

所有内存量单位统一为 MiB，速率为 MiB/s，时间为秒。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Priority(str, Enum):
    """Pod 优先级档位（对应调度优先级 / QoS 的粗略映射）。"""

    CRITICAL = "critical"  # 关键服务，重启必须保住
    NORMAL = "normal"      # 普通常驻（如 DaemonSet 监控）
    LOW = "low"            # 低优先级批量容器，压力下可被冻结


class PolicyKind(str, Enum):
    RECLAIM_FIRST = "reclaim_first"  # 先回收
    FREEZE_FIRST = "freeze_first"    # 先冻结低优先级容器


@dataclass(frozen=True)
class PodSpec:
    """单个 Pod 的静态规格与脚本化负载曲线。

    负载速率是“压力窗口内 / 压力消退后的基线”两段确定性曲线，
    模拟器按固定步长把速率积分为内存流量。
    """

    name: str
    priority: Priority
    #: 按 Pod 计算的内存保底（等价 Kubernetes requests）
    floor_mib: float
    #: t=0 时进程私有匿名内存（只能随进程退出释放）
    anon_mib: float
    #: t=0 时该 Pod 私有的干净页缓存（可立即回收）
    clean_private_mib: float = 0.0
    #: 内存上限（可选，用于 QoS / 超保底统计）
    limit_mib: Optional[float] = None
    #: 是否属于“压力下可冻结”的低优先级容器
    freezeable: bool = True
    #: 压力窗口内匿名内存增长速率（MiB/s）
    anon_growth_burst: float = 0.0
    #: 压力消退后的匿名内存增长基线
    anon_growth_baseline: float = 0.0
    #: 匿名内存增长上限（达到后停止增长，模拟工作集封顶）
    anon_cap_mib: Optional[float] = None
    #: 写入共享卷、进入 ``shared_dirty`` 的脏页生成速率
    dirty_gen_burst: float = 0.0
    dirty_gen_baseline: float = 0.0
    #: 是否为共享文件缓存的消费者（多个 Pod 共用同一缓存账本）
    shared_consumer: bool = False
    role: str = ""


@dataclass(frozen=True)
class Scenario:
    """一个“后台回写与关键服务重启同到”的节点场景。"""

    key: str
    title: str
    description: str = ""

    # 节点容量
    total_mib: float = 1240.0
    system_reserved_mib: float = 64.0

    # 仿真步进 / 时长
    dt_s: float = 0.1
    horizon_s: float = 22.0

    # 压力窗口：t in [0, pressure_end_s) 为突发负载期
    pressure_end_s: float = 14.0

    # 后台回写线程的稳定写出带宽（MiB/s）
    wb_rate_mib_s: float = 52.0

    # t=0 时全节点共享文件缓存（单一账本，多个容器共用一份）
    shared_clean_mib: float = 140.0
    shared_dirty_mib: float = 340.0
    #: 共享脏页的消费者数量（仅用于“重复计入”对照计算）
    shared_consumers: int = 2

    # 关键服务重启
    restart_pod: str = "core"
    #: 新进程启动并就绪前需要一次性落实的内存（重启突发）
    restart_need_mib: float = 300.0
    #: 新进程预热时长（内存落实后到服务就绪）
    warmup_s: float = 1.2
    #: 新进程就绪后旧进程收到 SIGTERM 到退出的宽限
    grace_s: float = 0.6
    #: 重启内存等待（回收/回写耗时）的 SLO 上限
    restart_slo_s: float = 12.0

    # 冻结解除条件：压力结束 + 冷却 + 节点空闲余量达标
    thaw_cooldown_s: float = 2.0
    thaw_min_free_mib: float = 100.0

    #: 干净页直接回收的参数化延迟（s/MiB），仅用于回收开销诊断，
    #: 主时钟中的停顿时长由流量动力学自然产生。
    clean_reclaim_latency_s_per_mib: float = 0.001

    pods: tuple[PodSpec, ...] = ()

    def pod(self, name: str) -> PodSpec:
        for p in self.pods:
            if p.name == name:
                return p
        raise KeyError(name)


@dataclass
class Event:
    """仿真时间线上的一个事件。"""

    t: float
    kind: str
    message: str
    data: dict = field(default_factory=dict)


@dataclass
class Snapshot:
    """某个仿真时刻的内存与冻结状态快照。"""

    t: float
    free_mib: float
    anon_total_mib: float
    clean_private_total_mib: float
    shared_clean_mib: float
    shared_dirty_mib: float
    liquid_mib: float          # free + 全部干净缓存：可立即动用
    cache_total_mib: float     # 全部页缓存（干净私有 + 共享干净 + 共享脏）
    pod_anon: dict[str, float]
    pod_frozen: dict[str, bool]


@dataclass
class Check:
    """一条核对结论。"""

    name: str
    passed: bool
    detail: str
    level: str = "ok"  # ok | warn | fail | na


@dataclass
class PodMetric:
    """单个 Pod 在一次策略运行中的统计。"""

    name: str
    role: str
    priority: str
    qos: str
    floor_mib: float
    limit_mib: Optional[float]
    anon_initial_mib: float
    anon_peak_mib: float
    anon_final_mib: float
    over_floor_peak_mib: float
    clean_private_initial_mib: float
    clean_reclaimed_mib: float
    frozen: bool
    frozen_at_s: Optional[float]
    thawed_at_s: Optional[float]
    freeze_span_s: float
    alloc_stall_s: float
    unmet_demand_mib: float


@dataclass
class RestartMetric:
    """关键服务重启过程的时间线与停顿指标。"""

    pod: str
    need_mib: float
    old_anon_mib: float
    requested_at_s: float
    granted_at_s: Optional[float]
    stall_s: Optional[float]          # 从请求到内存落实 = 内存导致的停顿
    ready_at_s: Optional[float]       # 新进程就绪（= granted + warmup）
    recovery_s: Optional[float]       # 从请求到就绪的总恢复时间
    old_released_at_s: Optional[float]
    deadline_s: float
    deadline_met: Optional[bool]
    completed: bool


@dataclass
class RunResult:
    """一个场景 × 一个策略的完整运行结果。"""

    scenario_key: str
    scenario_title: str
    strategy: str
    strategy_label: str
    snapshots: list[Snapshot]
    events: list[Event]
    pods: list[PodMetric]
    restart: RestartMetric
    checks: list[Check]

    # t=0 内存库存（三分类口径）
    inventory: dict
    # 可回收量口径
    reclaimable_clean_mib: float
    reclaimable_dirty_shared_mib: float
    reclaimable_cache_total_mib: float
    exit_only_anon_mib: float
    #: 若把共享缓存按消费者重复计入会虚增的量
    double_count_overstatement_mib: float

    # 运行期回收通量
    reclaimed_clean_private_mib: float
    reclaimed_clean_shared_mib: float
    wb_written_mib: float
    modeled_clean_reclaim_latency_s: float

    max_identity_err_mib: float
    elapsed_sim_s: float
