"""CLI 与报告序列化的冒烟测试。"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from node_sim.cli import main
from node_sim.engine import Engine
from node_sim.metrics import compare_runs
from node_sim.policies import FreezeFirstPolicy, ReclaimFirstPolicy
from node_sim.report import render_markdown, render_text, result_to_dict
from node_sim.scenarios import CANONICAL


class TestCliAndReport(unittest.TestCase):
    def test_list_command(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["list"])
        self.assertEqual(rc, 0)
        self.assertIn("canonical", buf.getvalue())
        self.assertIn("tight", buf.getvalue())

    def test_run_writes_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            json_path = td / "result.json"
            md_path = td / "report.md"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main([
                    "run", "--scenario", "canonical",
                    "--json", str(json_path), "--markdown", str(md_path),
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(json_path.exists())
            self.assertTrue(md_path.exists())

            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertIn("runs", payload)
            self.assertEqual(set(payload["runs"]), {"reclaim_first", "freeze_first"})
            self.assertIn("conclusions", payload)
            # JSON 可往返且包含时间线与核对项
            self.assertTrue(payload["runs"]["freeze_first"]["restart"]["completed"])
            self.assertTrue(
                any(c["name"] == "freeze_lifecycle"
                    for c in payload["runs"]["freeze_first"]["checks"])
            )
            md = md_path.read_text(encoding="utf-8")
            self.assertIn("节点内存模拟报告", md)
            self.assertIn("先冻结", md)
            self.assertIn("freeze.thaw", md)
            self.assertIn("只计一次", md)

    def test_render_contains_required_sections(self):
        r = Engine(CANONICAL, ReclaimFirstPolicy()).run()
        f = Engine(CANONICAL, FreezeFirstPolicy()).run()
        comp = compare_runs(CANONICAL, [r, f])
        text = render_text(CANONICAL, comp)
        md = render_markdown(CANONICAL, comp)
        for needle in (
            "内存保底", "干净缓存", "共享脏页", "只能随进程退出释放",
            "停顿时长" if "停顿时长" in text else "停顿",
            "PASS", "freeze.thaw",
        ):
            self.assertIn(needle, text, f"文本报告缺少 {needle!r}")
        for needle in ("## 1. 按 Pod 的内存保底台账", "## 3. 策略对比", "## 6. 结论"):
            self.assertIn(needle, md)

    def test_result_to_dict_is_json_safe(self):
        r = Engine(CANONICAL, ReclaimFirstPolicy()).run()
        d = result_to_dict(r)
        s = json.dumps(d, ensure_ascii=False)
        self.assertIn("reclaim_first", s)
        self.assertEqual(d["strategy"], "reclaim_first")
        self.assertIsInstance(d["snapshots"], list)
        self.assertGreater(len(d["snapshots"]), 100)


if __name__ == "__main__":
    unittest.main()
