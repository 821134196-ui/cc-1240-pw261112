"""加压变体：核对“只回收”会越过重启 SLO，而“先冻结”仍能保住保底。"""

import unittest

from node_sim.cli import main
from node_sim.engine import Engine
from node_sim.policies import FreezeFirstPolicy, ReclaimFirstPolicy
from node_sim.scenarios import TIGHT


class TestTightScenario(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = Engine(TIGHT, ReclaimFirstPolicy()).run()
        cls.f = Engine(TIGHT, FreezeFirstPolicy()).run()

    def test_reclaim_first_breaches_slo(self):
        self.assertFalse(self.r.restart.deadline_met)
        self.assertIsNotNone(self.r.restart.stall_s)
        self.assertGreater(self.r.restart.stall_s, TIGHT.restart_slo_s)
        slo_check = [c for c in self.r.checks if c.name == "critical_restart_slo"][0]
        self.assertFalse(slo_check.passed)
        self.assertEqual(slo_check.level, "fail")
        # 但最终仍在仿真窗口内完成（不是死锁）
        self.assertTrue(self.r.restart.completed)

    def test_freeze_first_holds_slo(self):
        self.assertTrue(self.f.restart.deadline_met)
        self.assertLess(self.f.restart.stall_s, 4.0)
        self.assertTrue(
            [c for c in self.f.checks if c.name == "critical_restart_slo"][0].passed
        )

    def test_cli_strict_exit_code(self):
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            rc_tight = main(["run", "--scenario", "tight", "--strict"])
            self.assertEqual(rc_tight, 2)
            rc_canonical = main(["run", "--scenario", "canonical", "--strict"])
            self.assertEqual(rc_canonical, 0)


if __name__ == "__main__":
    unittest.main()
