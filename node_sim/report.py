"""把仿真结果渲染成终端文本、Markdown 报告与 JSON 字典。"""

from __future__ import annotations

import dataclasses
import json
import unicodedata
from enum import Enum
from typing import Any

from .metrics import Comparison, low_pod_pause_total
from .model import PolicyKind, RunResult, Scenario


# ---------------------------------------------------------------- 宽度工具


def _w(s: Any) -> int:
    """字符串在终端中的显示宽度（中日韩全角字符算 2）。"""
    text = str(s)
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        for ch in text
    )


def _pad(s: Any, width: int) -> str:
    text = str(s)
    return text + " " * max(0, width - _w(text))


def _table(headers: list[str], rows: list[list[Any]], widths: list[int] | None = None) -> str:
    if widths is None:
        widths = [
            max([_w(h)] + [_w(r[i]) for r in rows]) for i, h in enumerate(headers)
        ]
    line = "  ".join(_pad(h, widths[i]) for i, h in enumerate(headers))
    sep = "  ".join("-" * widths[i] for i in range(len(headers)))
    body = ["  ".join(_pad(cell, widths[i]) for i, cell in enumerate(row)) for row in rows]
    return "\n".join([line, sep, *body])


def _check_line(c) -> str:
    mark = {"ok": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]", "na": "[ N/A ]"}.get(
        c.level, "[?]"
    )
    return f"  {mark} {c.name}：{c.detail}"


# ---------------------------------------------------------------- JSON


def result_to_dict(result: RunResult) -> dict[str, Any]:
    data = dataclasses.asdict(result)

    def _default(obj):
        if isinstance(obj, Enum):
            return obj.value
        return str(obj)

    # dataclasses.asdict 已递归转换 dataclass；Enum 字段在此兜底
    return json.loads(json.dumps(data, default=_default, ensure_ascii=False))


def comparison_to_dict(scen: Scenario, comp: Comparison) -> dict[str, Any]:
    return {
        "scenario": {
            "key": scen.key,
            "title": scen.title,
            "description": scen.description,
            "total_mib": scen.total_mib,
            "system_reserved_mib": scen.system_reserved_mib,
            "dt_s": scen.dt_s,
            "horizon_s": scen.horizon_s,
            "pressure_end_s": scen.pressure_end_s,
            "wb_rate_mib_s": scen.wb_rate_mib_s,
            "restart_need_mib": scen.restart_need_mib,
            "restart_slo_s": scen.restart_slo_s,
        },
        "runs": {key: result_to_dict(r) for key, r in comp.runs.items()},
        "conclusions": comp.conclusions,
    }


# ---------------------------------------------------------------- 文本报告


def _inventory_rows(scen: Scenario, r: RunResult) -> list[list[str]]:
    inv = r.inventory
    return [
        ["系统预留（内核/kubelet）", f"{inv['system_reserved_mib']:.0f}", "不参与分配"],
        ["进程私有匿名内存 anon", f"{inv['anon_total_mib']:.0f}", "只能随进程退出释放；冻结不回收"],
        ["Pod 私有干净页缓存", f"{inv['clean_private_total_mib']:.0f}", "可立即回收"],
        [
            f"共享干净页（{scen.shared_consumers} 容器共用·1 份）",
            f"{inv['shared_clean_mib']:.0f}",
            "可立即回收；共享账本只扣一次",
        ],
        [
            f"共享脏页·待回写（{scen.shared_consumers} 容器共用·1 份）",
            f"{inv['shared_dirty_mib']:.0f}",
            f"后台回写 {scen.wb_rate_mib_s:.0f} MiB/s 后才可回收",
        ],
        ["节点空闲 free", f"{inv['free_mib']:.0f}", "立即可用"],
        ["合计", f"{scen.total_mib:.0f}", ""],
    ]


def _pod_floor_rows(r: RunResult) -> list[list[str]]:
    rows = []
    for p in r.pods:
        rows.append(
            [
                p.name,
                p.role,
                p.priority,
                p.qos,
                f"{p.floor_mib:.0f}",
                "-" if p.limit_mib is None else f"{p.limit_mib:.0f}",
                f"{p.anon_initial_mib:.0f}",
                f"{p.anon_peak_mib:.0f}",
                f"{p.over_floor_peak_mib:.0f}",
            ]
        )
    return rows


def _strategy_compare_rows(comp: Comparison) -> list[list[str]]:
    r = comp.reclaim
    f = comp.freeze
    assert r is not None and f is not None

    def verdict(res: RunResult) -> str:
        if res.restart.deadline_met is None:
            return "未完成"
        return f"PASS（余量 {res.restart.deadline_s - (res.restart.stall_s or 0):.2f}s）" \
            if res.restart.deadline_met else \
            f"FAIL（超 SLO {(res.restart.stall_s or 0) - res.restart.deadline_s:.2f}s）"

    def stall(res: RunResult) -> str:
        return "-" if res.restart.stall_s is None else f"{res.restart.stall_s:.2f} s"

    r_freeze = "; ".join(
        f"{p.name} {p.freeze_span_s:.1f}s" for p in f.pods if p.frozen
    ) or "无"
    f_freeze = "不冻结"
    r_low_stall = sum(p.alloc_stall_s for p in r.pods if p.priority == "low")
    f_low_stall = sum(p.alloc_stall_s for p in f.pods if p.priority == "low")
    f_freeze_total = sum(p.freeze_span_s for p in f.pods if p.frozen)

    return [
        ["关键重启内存等待（停顿）", stall(r), stall(f)],
        [f"重启 SLO {r.restart.deadline_s:.0f}s 核对", verdict(r), verdict(f)],
        ["服务就绪时刻",
         "-" if r.restart.ready_at_s is None else f"{r.restart.ready_at_s:.2f} s",
         "-" if f.restart.ready_at_s is None else f"{f.restart.ready_at_s:.2f} s"],
        ["旧进程退出释放时刻",
         "-" if r.restart.old_released_at_s is None else f"{r.restart.old_released_at_s:.2f} s",
         "-" if f.restart.old_released_at_s is None else f"{f.restart.old_released_at_s:.2f} s"],
        ["t=0 可回收干净缓存", f"{r.reclaimable_clean_mib:.0f} MiB", f"{f.reclaimable_clean_mib:.0f} MiB"],
        ["t=0 待回写共享脏页", f"{r.reclaimable_dirty_shared_mib:.0f} MiB", f"{f.reclaimable_dirty_shared_mib:.0f} MiB"],
        ["可回收缓存存量合计", f"{r.reclaimable_cache_total_mib:.0f} MiB", f"{f.reclaimable_cache_total_mib:.0f} MiB"],
        ["exit-only 匿名内存（不可缓存回收）", f"{r.exit_only_anon_mib:.0f} MiB", f"{f.exit_only_anon_mib:.0f} MiB"],
        ["运行期回收·私有干净页", f"{r.reclaimed_clean_private_mib:.1f} MiB", f"{f.reclaimed_clean_private_mib:.1f} MiB"],
        ["运行期回收·共享干净页（单次账本）", f"{r.reclaimed_clean_shared_mib:.1f} MiB", f"{f.reclaimed_clean_shared_mib:.1f} MiB"],
        ["后台回写累计写出", f"{r.wb_written_mib:.1f} MiB", f"{f.wb_written_mib:.1f} MiB"],
        ["低优先级分配受阻合计", f"{r_low_stall:.2f} s", f"{f_low_stall:.2f} s"],
        ["低优先级冻结时长（按容器）", f_freeze, r_freeze],
        ["低优先级冻结总时长", "0.0 s", f"{f_freeze_total:.1f} s"],
        ["低优先级停顿总量（受阻+冻结）",
         f"{low_pod_pause_total(r):.2f} s", f"{low_pod_pause_total(f):.2f} s"],
        ["账本最大误差", f"{r.max_identity_err_mib:.1e} MiB", f"{f.max_identity_err_mib:.1e} MiB"],
    ]


def _timeline_text(result: RunResult, max_events: int = 12) -> str:
    lines = []
    for e in result.events[:max_events]:
        lines.append(f"  t={e.t:6.2f}s  [{e.kind}] {e.message}")
    if len(result.events) > max_events:
        lines.append(f"  … 其余 {len(result.events) - max_events} 条事件见 JSON 输出")
    return "\n".join(lines)


def render_text(scen: Scenario, comp: Comparison) -> str:
    r = comp.reclaim
    f = comp.freeze
    out: list[str] = []
    bar = "=" * 100
    thin = "-" * 100
    out.append(bar)
    out.append(f"节点内存模拟器 | 场景 {scen.key}：{scen.title}")
    out.append(
        f"节点 {scen.total_mib:.0f} MiB | 系统预留 {scen.system_reserved_mib:.0f} MiB | "
        f"步长 {scen.dt_s:.1f}s | 仿真 {scen.horizon_s:.0f}s | 回写带宽 {scen.wb_rate_mib_s:.0f} MiB/s"
    )
    out.append(bar)
    out.append("")
    out.append("一、按 Pod 计算的内存保底台账（MiB；峰值为仿真期间最大值）")
    out.append(thin)
    out.append(
        _table(
            ["Pod", "角色", "优先级", "QoS", "保底", "上限", "初始anon", "峰值anon", "超保底峰值"],
            _pod_floor_rows(r if r else f),
        )
    )
    floor_sum = sum(p.floor_mib for p in scen.pods)
    out.append(
        f"  → Σ Pod 保底 {floor_sum:.0f} + 系统预留 {scen.system_reserved_mib:.0f} "
        f"= {floor_sum + scen.system_reserved_mib:.0f} ≤ {scen.total_mib:.0f}，"
        f"静态保底可行（余量 {scen.total_mib - floor_sum - scen.system_reserved_mib:.0f} MiB）。"
    )
    out.append("")
    out.append("二、t=0 内存三分类账本（干净缓存 / 待回写共享页 / 进程退出-only）")
    out.append(thin)
    ref = r or f
    assert ref is not None
    out.append(_table(["内存类别", "MiB", "回收语义"], _inventory_rows(scen, ref), widths=[46, 10, 52]))
    inv = ref.inventory
    liquid0 = inv["free_mib"] + inv["clean_total_mib"]
    out.append(
        f"  → 即时流动性 = 空闲 {inv['free_mib']:.0f} + 干净缓存 {inv['clean_total_mib']:.0f} "
        f"= {liquid0:.0f} MiB；重启突发需求 {scen.restart_need_mib:.0f} MiB，"
        f"即时缺口 {max(0.0, scen.restart_need_mib - liquid0):.0f} MiB 须由回写流水线补齐。"
    )
    out.append(
        f"  → 共享缓存 {scen.shared_clean_mib + scen.shared_dirty_mib:.0f} MiB 被 "
        f"{scen.shared_consumers} 个容器共用，只计一次；朴素按容器重复计会把它算成 "
        f"{(scen.shared_clean_mib + scen.shared_dirty_mib) * scen.shared_consumers:.0f} MiB，"
        f"虚增 {ref.double_count_overstatement_mib:.0f} MiB。"
    )
    out.append("")
    out.append("三、两种策略核对对比")
    out.append(thin)
    out.append(
        _table(
            ["核对指标", f"先回收 · {PolicyKind.RECLAIM_FIRST.value}",
             f"先冻结 · {PolicyKind.FREEZE_FIRST.value}"],
            _strategy_compare_rows(comp),
            widths=[40, 30, 46],
        )
    )
    out.append("")
    out.append("四、逐项核对结论")
    out.append(thin)
    for res, tag in ((r, "先回收"), (f, "先冻结")):
        if res is None:
            continue
        out.append(f"【{tag}】{res.strategy_label}")
        for c in res.checks:
            out.append(_check_line(c))
        out.append("")
    out.append("五、关键事件时间线")
    out.append(thin)
    if r is not None:
        out.append("【先回收】")
        out.append(_timeline_text(r))
        out.append("")
    if f is not None:
        out.append("【先冻结】")
        out.append(_timeline_text(f))
        out.append("")
    out.append("六、结论")
    out.append(thin)
    for i, c in enumerate(comp.conclusions, 1):
        out.append(f"  {i}. {c}")
    out.append(bar)
    return "\n".join(out)


# ---------------------------------------------------------------- Markdown


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(c).replace("\n", " ") for c in row) + " |")
    return "\n".join(lines)


def render_markdown(scen: Scenario, comp: Comparison, chart_filename: str | None = None) -> str:
    r = comp.reclaim
    f = comp.freeze
    out: list[str] = []
    out.append(f"# 节点内存模拟报告：{scen.title}")
    out.append("")
    if chart_filename:
        out.append(f"![内存时间线对比]({chart_filename})")
        out.append("")
        out.append(
            f"*图：上方面板为【先回收】、下方为【先冻结】；蓝线＝即时流动性，"
            f"橙线＝待回写共享脏页，红虚线＝重启需求 {scen.restart_need_mib:.0f} MiB，"
            f"红带＝重启停顿窗口，紫带/紫条＝低优先级冻结区间。*"
        )
        out.append("")
    out.append(f"- 场景 key：`{scen.key}`")
    out.append(f"- 节点内存：{scen.total_mib:.0f} MiB（系统预留 {scen.system_reserved_mib:.0f} MiB）")
    out.append(f"- 仿真步长 {scen.dt_s:.1f}s / 时长 {scen.horizon_s:.0f}s；"
               f"后台回写带宽 {scen.wb_rate_mib_s:.0f} MiB/s；压力窗口 {scen.pressure_end_s:.0f}s")
    out.append(f"- 重启突发需求 {scen.restart_need_mib:.0f} MiB，SLO {scen.restart_slo_s:.0f}s，"
               f"预热 {scen.warmup_s:.1f}s + 旧进程宽限 {scen.grace_s:.1f}s")
    out.append("")
    out.append("## 1. 按 Pod 的内存保底台账")
    out.append("")
    out.append(
        _md_table(
            ["Pod", "角色", "优先级", "QoS", "保底 MiB", "上限 MiB",
             "初始 anon", "峰值 anon", "超保底峰值"],
            _pod_floor_rows(r or f),
        )
    )
    floor_sum = sum(p.floor_mib for p in scen.pods)
    out.append("")
    out.append(f"Σ 保底 **{floor_sum:.0f} MiB** + 系统预留 "
               f"{scen.system_reserved_mib:.0f} = {floor_sum + scen.system_reserved_mib:.0f} "
               f"≤ {scen.total_mib:.0f}，静态保底可行。")
    out.append("")
    out.append("## 2. t=0 内存三分类（共享缓存只计一次）")
    out.append("")
    ref = r or f
    assert ref is not None
    out.append(_md_table(["内存类别", "MiB", "回收语义"], _inventory_rows(scen, ref)))
    out.append("")
    out.append(f"即时流动性 = 空闲 {ref.inventory['free_mib']:.0f} + 干净缓存 "
               f"{ref.inventory['clean_total_mib']:.0f} = "
               f"**{ref.inventory['free_mib'] + ref.inventory['clean_total_mib']:.0f} MiB**；"
               f"重启缺口 "
               f"**{max(0.0, scen.restart_need_mib - ref.inventory['free_mib'] - ref.inventory['clean_total_mib']):.0f} MiB** "
               f"依赖共享脏页回写。")
    out.append("")
    out.append(f"> 共享缓存 {scen.shared_clean_mib + scen.shared_dirty_mib:.0f} MiB 由 "
               f"{scen.shared_consumers} 个容器共用，**全节点只计一次、回收只扣一次**；"
               f"按容器重复计会虚增 **{ref.double_count_overstatement_mib:.0f} MiB**。"
               f"匿名内存 {ref.exit_only_anon_mib:.0f} MiB 只能随进程退出释放。")
    out.append("")
    out.append("## 3. 策略对比")
    out.append("")
    out.append(
        _md_table(
            ["核对指标", "先回收 reclaim-first", "先冻结 freeze-first"],
            _strategy_compare_rows(comp),
        )
    )
    out.append("")
    out.append("## 4. 逐项核对")
    out.append("")
    for res, tag in ((r, "先回收"), (f, "先冻结")):
        if res is None:
            continue
        out.append(f"### {tag}")
        out.append("")
        for c in res.checks:
            icon = {"ok": "✅", "warn": "⚠️", "fail": "❌", "na": "➖"}.get(c.level, "❔")
            out.append(f"- {icon} **{c.name}**：{c.detail}")
        out.append("")
    out.append("## 5. 关键事件时间线")
    out.append("")
    for res, tag in ((r, "先回收"), (f, "先冻结")):
        if res is None:
            continue
        out.append(f"### {tag}")
        out.append("")
        for e in res.events:
            out.append(f"- `t={e.t:6.2f}s` **{e.kind}**：{e.message}")
        out.append("")
    out.append("## 6. 结论")
    out.append("")
    for i, c in enumerate(comp.conclusions, 1):
        out.append(f"{i}. {c}")
    out.append("")
    return "\n".join(out)
