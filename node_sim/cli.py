"""命令行入口：``python -m node_sim run``。

示例：
    python -m node_sim run                       # canonical 场景，终端对比报告
    python -m node_sim run --scenario tight      # 加压场景
    python -m node_sim run --json out.json --markdown report.md
    python -m node_sim list                      # 列出内置场景
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .engine import Engine
from .metrics import compare_runs
from .policies import build_policy
from .report import comparison_to_dict, render_markdown, render_text, result_to_dict
from .chart import render_timeline_svg
from .scenarios import SCENARIOS, get_scenario


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def cmd_list(_args: argparse.Namespace) -> int:
    print(f"node-mem-sim {__version__}")
    for key, scen in SCENARIOS.items():
        print(f"  {key:10s}  {scen.title}")
        print(f"             {scen.description}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    scen = get_scenario(args.scenario)
    strategies = args.strategies.split(",") if args.strategies else [
        "reclaim_first",
        "freeze_first",
    ]
    runs = []
    for kind in strategies:
        policy = build_policy(kind)
        runs.append(Engine(scen, policy).run())

    if len(runs) == 2 and len(strategies) == 2:
        comp = compare_runs(scen, runs)
        payload = comparison_to_dict(scen, comp)
    else:
        # 单策略模式：直接渲染该结果的文本/Markdown 简化版
        from .metrics import Comparison

        comp = Comparison(scenario_key=scen.key, runs={r.strategy: r for r in runs})
        comp.conclusions = ["单策略运行（未做双策略对比）。"]
        payload = {"scenario": {"key": scen.key}, "runs": {r.strategy: result_to_dict(r) for r in runs}}

    chart_link = None
    if args.chart:
        if len(comp.runs) < 2:
            print("[warn] SVG 时间线图需要同时运行两种策略，已跳过 --chart", file=sys.stderr)
        else:
            svg = render_timeline_svg(scen, comp)
            chart_path = Path(args.chart)
            chart_path.parent.mkdir(parents=True, exist_ok=True)
            chart_path.write_text(svg, encoding="utf-8")
            # Markdown 与 SVG 约定放在同一目录，使用相对文件名引用
            chart_link = chart_path.name
            print(f"[written] SVG 时间线图 -> {args.chart}")

    text = render_text(scen, comp)
    md = render_markdown(scen, comp, chart_filename=chart_link)

    print(text)

    if args.markdown:
        Path(args.markdown).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown).write_text(md, encoding="utf-8")
        print(f"\n[written] Markdown 报告 -> {args.markdown}")
    if args.json:
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[written] JSON 结果 -> {args.json}")

    # 退出码：任一策略的关键 SLO 核对失败则返回 2（便于 CI / 脚本核对）
    failed = [
        r.strategy
        for r in runs
        if any(c.name == "critical_restart_slo" and not c.passed for c in r.checks)
    ]
    if failed and args.strict:
        print(f"\n[strict] 以下策略未通过重启 SLO 核对：{', '.join(failed)}", file=sys.stderr)
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="node_sim",
        description="节点内存保底/共享缓存回收/冻结策略模拟器",
    )
    parser.add_argument("--version", action="version", version=f"node-mem-sim {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="运行场景并对比策略")
    p_run.add_argument("--scenario", "-s", default="canonical", choices=sorted(SCENARIOS))
    p_run.add_argument(
        "--strategies",
        default="",
        help="逗号分隔的策略名（默认 reclaim_first,freeze_first）",
    )
    p_run.add_argument("--json", default=None, help="把完整结果写入 JSON 文件")
    p_run.add_argument("--markdown", default=None, help="把 Markdown 报告写入文件")
    p_run.add_argument("--chart", default=None, help="把 SVG 时间线对比图写入文件")
    p_run.add_argument(
        "--strict",
        action="store_true",
        help="任一策略重启 SLO 失败时以退出码 2 结束",
    )
    p_run.set_defaults(func=cmd_run)

    p_list = sub.add_parser("list", help="列出内置场景")
    p_list.set_defaults(func=cmd_list)
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
