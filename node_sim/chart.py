"""生成自包含的静态 SVG 时间线对比图（无第三方依赖）。

图的任务是“随时间变化 + 事件/区间标注”，因此采用上下两个小多面板
（两种策略共用同一时间轴与 MiB 量程，便于直接比较停顿窗口）：

* 蓝线 ``#2a78d6``（调色板 slot 1，已过 CVD/对比度校验）：
  即时流动性 = 空闲 + 全部干净缓存；
* 橙线 ``#eb6834``（slot 2）：待回写的共享脏页积压；
* 红色虚线（状态色 ``#d03b3b``，配文字标签，不单靠颜色）：重启需求 300 MiB；
* 红色淡带：重启内存停顿窗口 [0, 落实时刻]；
* 紫色淡带 + 状态条：低优先级容器冻结区间 [0, 解冻时刻]。

数值明细表在 Markdown/JSON 报告中，构成图表的 table view。
"""

from __future__ import annotations

import html
from typing import Optional

from .metrics import Comparison
from .model import PolicyKind, Scenario


# 经验证的 reference light 调色板（见 dataviz/references/palette.md）
C_BLUE = "#2a78d6"
C_ORANGE = "#eb6834"
C_CRITICAL = "#d03b3b"
C_CRITICAL_DARK = "#b3261e"
C_GOOD = "#0ca30c"
C_VIOLET = "#6250d6"
C_INK = "#0b0b0b"
C_INK_2 = "#52514e"
C_MUTED = "#898781"
C_GRID = "#e1e0d9"
C_AXIS = "#c3c2b7"
C_SURFACE = "#fcfcfb"


def _esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def render_timeline_svg(scen: Scenario, comp: Comparison) -> str:
    r = comp.reclaim
    f = comp.freeze
    if r is None or f is None:
        raise ValueError("timeline chart requires both strategy runs")

    W = 1180
    L = 70          # 绘图区左缘
    R = 1000        # 绘图区右缘（右侧留直接标签空间）
    PW = R - L
    Y_MAX = 560.0
    PANEL_H = 232.0
    panels = [
        (r, 108.0, "策略一 · 先回收 reclaim-first"),
        (f, 408.0, "策略二 · 先冻结 freeze-first"),
    ]
    H = 700.0

    def x(t: float) -> float:
        return L + max(0.0, min(scen.horizon_s, t)) / scen.horizon_s * PW

    def y(mib: float, top: float) -> float:
        return top + PANEL_H - max(0.0, min(Y_MAX, mib)) / Y_MAX * PANEL_H

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="system-ui,-apple-system,&quot;Segoe UI&quot;,sans-serif" '
        f'role="img" aria-label="{_esc(scen.title)}：两种策略内存时间线对比">'
    )
    parts.append(f'<rect width="{W}" height="{H}" fill="{C_SURFACE}"/>')

    # ---- 标题与图例 ----
    parts.append(
        f'<text x="{L}" y="30" font-size="19" font-weight="700" fill="{C_INK}">'
        f"{_esc('节点内存模拟：后台回写 × 关键服务重启 同到 —— 两策略时间线对比')}</text>"
    )
    legend_items = [
        (C_BLUE, "line", "即时流动性（空闲+干净缓存）"),
        (C_ORANGE, "line", "待回写共享脏页"),
        (C_CRITICAL, "dash", "重启需求 300 MiB"),
        (C_CRITICAL, "wash", "重启停顿窗口"),
        (C_VIOLET, "wash", "低优先级冻结区间"),
    ]
    lx = L
    ly = 56
    for color, kind, label in legend_items:
        if kind == "line":
            parts.append(
                f'<line x1="{lx}" y1="{ly-4}" x2="{lx+22}" y2="{ly-4}" '
                f'stroke="{color}" stroke-width="2.6" stroke-linecap="round"/>'
            )
        elif kind == "dash":
            parts.append(
                f'<line x1="{lx}" y1="{ly-4}" x2="{lx+22}" y2="{ly-4}" '
                f'stroke="{color}" stroke-width="1.8" stroke-dasharray="5 3"/>'
            )
        else:
            parts.append(
                f'<rect x="{lx}" y="{ly-11}" width="22" height="12" rx="3" '
                f'fill="{color}" fill-opacity="0.14" stroke="{color}" stroke-opacity="0.5"/>'
            )
        parts.append(
            f'<text x="{lx+30}" y="{ly}" font-size="12" fill="{C_INK_2}">{_esc(label)}</text>'
        )
        lx += 30 + 12 * len(label) + 26

    # ---- 每个面板 ----
    for result, top, title in panels:
        bottom = top + PANEL_H
        stall = result.restart.stall_s
        grant = result.restart.granted_at_s
        thaw = None
        frozen_pods = [p for p in result.pods if p.frozen and p.thawed_at_s is not None]
        if frozen_pods:
            thaw = max(p.thawed_at_s or 0.0 for p in frozen_pods)

        # 面板标题（含 SLO 判定状态，状态色 + 文字，不单靠颜色）
        if result.restart.deadline_met:
            verdict = f"停顿 {stall:.2f}s · SLO {result.restart.deadline_s:.0f}s 核对 PASS"
            vcolor = C_GOOD
        else:
            over = (stall or 0) - result.restart.deadline_s
            verdict = f"停顿 {stall:.2f}s · SLO {result.restart.deadline_s:.0f}s 核对 FAIL（超 {over:.2f}s）"
            vcolor = C_CRITICAL_DARK
        parts.append(
            f'<text x="{L}" y="{top-14}" font-size="14" font-weight="700" fill="{C_INK}">{_esc(title)}</text>'
        )
        parts.append(
            f'<text x="{R}" y="{top-14}" font-size="12.5" font-weight="600" '
            f'fill="{vcolor}" text-anchor="end">● {_esc(verdict)}</text>'
        )

        # 网格 + Y 轴刻度（0..500，步长 100）
        for m in range(0, 501, 100):
            yy = y(float(m), top)
            parts.append(
                f'<line x1="{L}" y1="{yy:.1f}" x2="{R}" y2="{yy:.1f}" '
                f'stroke="{C_GRID}" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{L-10}" y="{yy+4:.1f}" font-size="11" fill="{C_MUTED}" '
                f'text-anchor="end" style="font-variant-numeric:tabular-nums">{m}</text>'
            )
        # X 轴刻度（每 2s）
        for t_tick in range(0, int(scen.horizon_s) + 1, 2):
            xx = x(float(t_tick))
            parts.append(
                f'<line x1="{xx:.1f}" y1="{bottom}" x2="{xx:.1f}" y2="{bottom+5}" '
                f'stroke="{C_AXIS}" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{xx:.1f}" y="{bottom+19}" font-size="11" fill="{C_MUTED}" '
                f'text-anchor="middle" style="font-variant-numeric:tabular-nums">{t_tick}</text>'
            )
        parts.append(
            f'<line x1="{L}" y1="{bottom}" x2="{R}" y2="{bottom}" stroke="{C_AXIS}" stroke-width="1.2"/>'
        )
        parts.append(
            f'<text x="{L-46}" y="{top+PANEL_H/2:.0f}" font-size="12" fill="{C_INK_2}" '
            f'text-anchor="middle" transform="rotate(-90 {L-46} {top+PANEL_H/2:.0f})">MiB</text>'
        )

        # 压力消退竖线
        px = x(scen.pressure_end_s)
        parts.append(
            f'<line x1="{px:.1f}" y1="{top}" x2="{px:.1f}" y2="{bottom}" '
            f'stroke="{C_AXIS}" stroke-width="1" stroke-dasharray="3 4"/>'
        )
        parts.append(
            f'<text x="{px+6:.1f}" y="{top+14}" font-size="11" fill="{C_MUTED}">压力消退 {scen.pressure_end_s:.0f}s</text>'
        )

        # 冻结区间淡带 + 顶部状态条
        if thaw is not None:
            tx = x(thaw)
            parts.append(
                f'<rect x="{L}" y="{top}" width="{tx-L:.1f}" height="{PANEL_H}" '
                f'fill="{C_VIOLET}" fill-opacity="0.07"/>'
            )
            parts.append(
                f'<rect x="{L}" y="{top+2}" width="{tx-L:.1f}" height="8" rx="4" '
                f'fill="{C_VIOLET}" fill-opacity="0.55"/>'
            )
            parts.append(
                f'<text x="{L+8}" y="{top+19}" font-size="11.5" font-weight="600" fill="{C_VIOLET}">'
                f'{_esc(f"低优先级冻结 0–{thaw:.1f}s（anon 保留、停止分配/写入）")}</text>'
            )
            parts.append(
                f'<line x1="{tx:.1f}" y1="{top}" x2="{tx:.1f}" y2="{bottom}" '
                f'stroke="{C_VIOLET}" stroke-width="1.4" stroke-dasharray="4 3"/>'
            )
            parts.append(
                f'<polygon points="{tx:.1f},{bottom-2} {tx-5:.1f},{bottom-11} {tx+5:.1f},{bottom-11}" '
                f'fill="{C_VIOLET}"/>'
            )
            parts.append(
                f'<text x="{tx+8:.1f}" y="{bottom-8}" font-size="11" font-weight="600" fill="{C_VIOLET}">'
                f'{_esc(f"解冻 {thaw:.0f}s")}</text>'
            )

        # 重启停顿窗口红带（标签固定在面板左上，避免窄带时溢出轴区）
        if grant is not None:
            gx = x(grant)
            parts.append(
                f'<rect x="{L}" y="{top}" width="{gx-L:.1f}" height="{PANEL_H}" '
                f'fill="{C_CRITICAL}" fill-opacity="0.09"/>'
            )
            parts.append(
                f'<text x="{L+8}" y="{top+52}" font-size="11.5" font-weight="700" '
                f'fill="{C_CRITICAL_DARK}">■ {_esc(f"重启停顿窗口 {stall:.2f}s")}</text>'
            )

        # 旧进程退出标注的数据定位（渲染放在折线与落实点之后，保证压在最上层）
        release_at = result.restart.old_released_at_s
        release_ann = None
        if release_at is not None:
            post = next(
                (s for s in result.snapshots
                 if abs(s.t - (release_at + scen.dt_s)) < 1e-6),
                None,
            )
            if post is not None:
                release_ann = (x(post.t), y(post.liquid_mib, top), release_at)

        # 重启需求阈值线（300 MiB）
        ty = y(scen.restart_need_mib, top)
        parts.append(
            f'<line x1="{L}" y1="{ty:.1f}" x2="{R}" y2="{ty:.1f}" '
            f'stroke="{C_CRITICAL}" stroke-width="1.6" stroke-dasharray="7 4"/>'
        )
        parts.append(
            f'<text x="{R-6}" y="{ty-7:.1f}" font-size="11.5" font-weight="600" '
            f'fill="{C_CRITICAL_DARK}" text-anchor="end">重启需求 {scen.restart_need_mib:.0f} MiB</text>'
        )

        # 数据折线
        def path_for(key: str) -> str:
            pts = []
            for s in result.snapshots:
                val = getattr(s, key)
                pts.append(f"{x(s.t):.1f},{y(val, top):.1f}")
            return "M" + " L".join(pts)

        liquid_path = path_for("liquid_mib")
        dirty_path = path_for("shared_dirty_mib")
        parts.append(
            f'<path d="{dirty_path}" fill="none" stroke="{C_ORANGE}" stroke-width="2" '
            f'stroke-linejoin="round" stroke-linecap="round" opacity="0.95">'
            f"<title>{_esc('待回写共享脏页积压（MiB）')}</title></path>"
        )
        parts.append(
            f'<path d="{liquid_path}" fill="none" stroke="{C_BLUE}" stroke-width="2.4" '
            f'stroke-linejoin="round" stroke-linecap="round">'
            f"<title>{_esc('即时流动性 = 空闲 + 干净缓存（MiB）')}</title></path>"
        )

        # 落实点标记（蓝线与 300 阈值交点附近）
        if grant is not None:
            gx = x(grant)
            gy = y(scen.restart_need_mib, top)
            parts.append(
                f'<circle cx="{gx:.1f}" cy="{gy:.1f}" r="5.5" fill="{C_CRITICAL}" '
                f'stroke="{C_SURFACE}" stroke-width="2">'
                f"<title>{_esc(f'重启内存落实 t={grant:.2f}s，等待停顿 {stall:.2f}s')}</title></circle>"
            )
            label_x = gx + 10 if gx < R - 150 else gx - 10
            anchor = "start" if gx < R - 150 else "end"
            parts.append(
                f'<text x="{label_x:.1f}" y="{gy-26:.1f}" font-size="12" font-weight="700" '
                f'fill="{C_INK}" text-anchor="{anchor}" '
                f'paint-order="stroke" stroke="{C_SURFACE}" stroke-width="3.5" '
                f'stroke-linejoin="round">{_esc(f"内存落实 t={grant:.2f}s")}</text>'
            )

        # 旧进程退出台阶标注（折线之上；小圆点标记跳变顶点，标签置下方并加光晕，
        # 位置已避开“内存落实”标签——两者在时间轴上仅相距 warmup+grace+dt）
        if release_ann is not None:
            rx, ry, rat = release_ann
            old_mib = result.restart.old_anon_mib
            release_tip = (
                f"旧进程于 {rat:.2f}s 退出，释放 {old_mib:.0f} MiB "
                "匿名内存（只能随进程退出释放）"
            )
            parts.append(
                f'<circle cx="{rx:.1f}" cy="{ry:.1f}" r="3.4" fill="{C_INK_2}" '
                f'stroke="{C_SURFACE}" stroke-width="1.6">'
                f"<title>{_esc(release_tip)}</title></circle>"
            )
            label_text = f"旧进程退出 +{old_mib:.0f} MiB"
            lx2 = rx + 12
            anchor2 = "start"
            if lx2 + 175 > R:
                lx2 = rx - 12
                anchor2 = "end"
            ly2 = ry + 25
            parts.append(
                f'<text x="{lx2:.1f}" y="{ly2:.1f}" font-size="11" font-weight="600" '
                f'fill="{C_INK_2}" text-anchor="{anchor2}" '
                f'paint-order="stroke" stroke="{C_SURFACE}" stroke-width="3.5" '
                f'stroke-linejoin="round">{_esc(label_text)}</text>'
            )

        # 线端直接标签（右侧留白区）
        last = result.snapshots[-1]
        ly_liquid = y(last.liquid_mib, top)
        ly_dirty = y(last.shared_dirty_mib, top)
        # 避免两个端标签重叠
        if abs(ly_liquid - ly_dirty) < 18:
            ly_dirty = ly_liquid + 18
        ly_liquid = min(max(ly_liquid, top + 12), bottom - 4)
        ly_dirty = min(max(ly_dirty, top + 12), bottom - 4)
        parts.append(
            f'<circle cx="{R+8}" cy="{ly_liquid:.1f}" r="3" fill="{C_BLUE}"/>'
            f'<text x="{R+16}" y="{ly_liquid+4:.1f}" font-size="11.5" font-weight="600" fill="{C_INK_2}">'
            f'{_esc(f"流动性 {last.liquid_mib:.0f}")}</text>'
        )
        parts.append(
            f'<circle cx="{R+8}" cy="{ly_dirty:.1f}" r="3" fill="{C_ORANGE}"/>'
            f'<text x="{R+16}" y="{ly_dirty+4:.1f}" font-size="11.5" font-weight="600" fill="{C_INK_2}">'
            f'{_esc(f"脏页 {last.shared_dirty_mib:.0f}")}</text>'
        )

    # ---- 底部脚注 ----
    footer = (
        "确定性仿真（dt=0.1s）；共享文件缓存按全节点单一账本计量、回收只扣一次；"
        "逐时刻数值与核对项见 JSON / Markdown 报告。"
    )
    parts.append(
        f'<text x="{L}" y="{H-14}" font-size="11" fill="{C_MUTED}">'
        f"{_esc(footer)}</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)
