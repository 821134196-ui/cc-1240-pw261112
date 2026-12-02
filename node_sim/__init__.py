"""节点内存模拟器（node-mem-sim）。

一个只依赖 Python 标准库的离散时间/流量仿真器，用来核对节点在
“后台回写 + 关键服务重启”同时到达时的内存保底、可回收量与停顿时长，
并对比两种响应顺序：

* ``reclaim_first``  —— 先回收页缓存（干净页立即丢弃、共享脏页等回写），
  低优先级容器继续运行；
* ``freeze_first``   —— 先通过 cgroup freezer 语义冻结低优先级容器
  （不释放其匿名内存、但停止分配与脏页生成），再走同一套回收流水线，
  压力消退且余量恢复后解冻。

内存被严格分成四类账本（单位均为 MiB）：

``system_reserved``
    内核 / kubelet / 系统守护进程预留，不参与分配。
``anon[p]``
    Pod ``p`` 进程私有的匿名页，**只能随进程退出释放**，冻结不会回收它。
``clean_private[p]``
    Pod ``p`` 私有的干净页缓存，可立即回收。
``shared_clean`` / ``shared_dirty``
    多个容器共享的文件缓存（同一共享卷 / 同一镜像层），**全节点只有一份**，
    绝不按容器重复计入；脏共享页必须先经回写变成干净页，才能被回收。
"""

from __future__ import annotations

__version__ = "1.0.0"

from .model import (
    Event,
    PolicyKind,
    PodMetric,
    PodSpec,
    Priority,
    RunResult,
    Scenario,
    Snapshot,
    Check,
)
from .scenarios import CANONICAL, TIGHT, SCENARIOS, get_scenario
from .engine import Engine
from .policies import ReclaimFirstPolicy, FreezeFirstPolicy, build_policy
from .metrics import verify_run, compare_runs
from .report import render_text, render_markdown, result_to_dict

__all__ = [
    "__version__",
    "Event",
    "PolicyKind",
    "PodMetric",
    "PodSpec",
    "Priority",
    "RunResult",
    "Scenario",
    "Snapshot",
    "Check",
    "CANONICAL",
    "TIGHT",
    "SCENARIOS",
    "get_scenario",
    "Engine",
    "ReclaimFirstPolicy",
    "FreezeFirstPolicy",
    "build_policy",
    "verify_run",
    "compare_runs",
    "render_text",
    "render_markdown",
    "result_to_dict",
]
