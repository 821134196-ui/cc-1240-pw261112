"""SVG 时间线图生成测试。"""

import unittest

from node_sim.chart import render_timeline_svg
from node_sim.engine import Engine
from node_sim.metrics import compare_runs
from node_sim.policies import FreezeFirstPolicy, ReclaimFirstPolicy
from node_sim.scenarios import CANONICAL, TIGHT


class TestChart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = Engine(CANONICAL, ReclaimFirstPolicy()).run()
        f = Engine(CANONICAL, FreezeFirstPolicy()).run()
        cls.comp = compare_runs(CANONICAL, [r, f])
        cls.svg = render_timeline_svg(CANONICAL, cls.comp)

    def test_svg_structure_and_annotations(self):
        self.assertTrue(self.svg.startswith("<svg"))
        self.assertTrue(self.svg.rstrip().endswith("</svg>"))
        self.assertNotIn("None", self.svg)
        # 两条策略面板都在
        self.assertIn("先回收 reclaim-first", self.svg)
        self.assertIn("先冻结 freeze-first", self.svg)
        # 关键数值标注
        self.assertIn("9.90", self.svg)
        self.assertIn("1.70", self.svg)
        self.assertIn("重启需求 300 MiB", self.svg)
        self.assertIn("解冻 16s", self.svg)
        self.assertIn("压力消退 14s", self.svg)
        self.assertIn("旧进程退出 +240 MiB", self.svg)
        self.assertIn("重启停顿窗口", self.svg)
        # 两条折线 + 阈值线
        self.assertGreaterEqual(self.svg.count("<path"), 2)
        self.assertIn("#2a78d6", self.svg)
        self.assertIn("#eb6834", self.svg)

    def test_tight_chart_renders_fail_verdict(self):
        r = Engine(TIGHT, ReclaimFirstPolicy()).run()
        f = Engine(TIGHT, FreezeFirstPolicy()).run()
        svg = render_timeline_svg(TIGHT, compare_runs(TIGHT, [r, f]))
        self.assertIn("FAIL", svg)
        self.assertIn("14.10", svg)


if __name__ == "__main__":
    unittest.main()
