"""Canonical 场景下两种策略的行为与核对结论测试。"""

import unittest

from node_sim.engine import Engine
from node_sim.metrics import compare_runs
from node_sim.policies import FreezeFirstPolicy, ReclaimFirstPolicy
from node_sim.scenarios import CANONICAL


def run_both(scen=CANONICAL):
    r = Engine(scen, ReclaimFirstPolicy()).run()
    f = Engine(scen, FreezeFirstPolicy()).run()
    return r, f, compare_runs(scen, [r, f])


class TestCanonicalOutcomes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r, cls.f, cls.comp = run_both()

    def test_both_restart_completed_and_slo(self):
        for res in (self.r, self.f):
            self.assertTrue(res.restart.completed, res.strategy)
            self.assertIsNotNone(res.restart.granted_at_s)
            self.assertTrue(res.restart.deadline_met, res.strategy)
            self.assertEqual(
                any(c.name == "critical_restart_slo" and c.passed for c in res.checks),
                True,
            )

    def test_freeze_first_is_much_faster(self):
        rs = self.r.restart.stall_s
        fs = self.f.restart.stall_s
        self.assertIsNotNone(rs, fs)
        # 手算配平：R ≈ 9.9s（接近 12s SLO），F ≈ 1.7s
        self.assertGreaterEqual(rs, 8.0)
        self.assertLessEqual(rs, 11.5)
        self.assertGreaterEqual(fs, 1.0)
        self.assertLessEqual(fs, 3.0)
        self.assertGreater(rs - fs, 5.0)

    def test_restart_timeline_ordering(self):
        for res in (self.r, self.f):
            g = res.restart.granted_at_s
            self.assertAlmostEqual(
                res.restart.ready_at_s, g + CANONICAL.warmup_s, places=6
            )
            self.assertAlmostEqual(
                res.restart.old_released_at_s,
                g + CANONICAL.warmup_s + CANONICAL.grace_s,
                places=6,
            )

    def test_reclaim_policy_never_freezes(self):
        self.assertTrue(all(not p.frozen for p in self.r.pods))
        freeze_check = [c for c in self.r.checks if c.name == "freeze_lifecycle"][0]
        self.assertEqual(freeze_check.level, "na")

    def test_freeze_policy_freezes_low_pods_and_thaws(self):
        frozen = {p.name: p for p in self.f.pods if p.frozen}
        self.assertEqual(set(frozen), {"indexer", "processor"})
        for pm in frozen.values():
            self.assertEqual(pm.frozen_at_s, 0.0)
            self.assertIsNotNone(pm.thawed_at_s)
            # 压力 14s + 冷却 2s = 16s 解冻
            self.assertAlmostEqual(pm.thawed_at_s, 16.0, places=6)
            self.assertAlmostEqual(pm.freeze_span_s, 16.0, places=6)
        # core / monitor 不被冻结
        by_name = {p.name: p for p in self.f.pods}
        self.assertFalse(by_name["core"].frozen)
        self.assertFalse(by_name["monitor"].frozen)

        fc = [c for c in self.f.checks if c.name == "freeze_lifecycle"][0]
        self.assertTrue(fc.passed, fc.detail)

    def test_frozen_anon_held_constant(self):
        for name in ("indexer", "processor"):
            series = [
                s.pod_anon[name]
                for s in self.f.snapshots
                if s.pod_frozen[name]
            ]
            self.assertTrue(series)
            self.assertAlmostEqual(max(series) - min(series), 0.0, places=4)
            # 冻结前初始 anon 原样保留（冻结不释放 exit-only 内存）
            initial = CANONICAL.pod(name).anon_mib
            self.assertAlmostEqual(series[0], initial, places=3)

    def test_thaw_event_present_and_after_pressure(self):
        thaw_events = [e for e in self.f.events if e.kind == "freeze.thaw"]
        self.assertEqual(len(thaw_events), 1)
        self.assertGreaterEqual(thaw_events[0].t, CANONICAL.pressure_end_s + CANONICAL.thaw_cooldown_s - 1e-9)
        apply_events = [e for e in self.f.events if e.kind == "freeze.apply"]
        self.assertEqual(len(apply_events), 1)
        self.assertEqual(apply_events[0].t, 0.0)

    def test_shared_cache_reclaimed_once_ledger(self):
        # F 无新增脏页生成（冻结），初始 340 脏页全部经回写；
        # 共享干净回收量 == 初始共享干净 140 + 回写量 340（+解冻后基线少量）
        self.assertAlmostEqual(
            self.f.reclaimed_clean_shared_mib,
            CANONICAL.shared_clean_mib + self.f.wb_written_mib,
            places=4,
        )
        self.assertGreaterEqual(self.f.wb_written_mib, CANONICAL.shared_dirty_mib - 1e-6)
        # 两种策略的 t=0 可回收存量口径一致
        self.assertAlmostEqual(
            self.r.reclaimable_cache_total_mib,
            self.f.reclaimable_cache_total_mib,
        )
        self.assertAlmostEqual(self.r.reclaimable_cache_total_mib, 510.0, places=6)

    def test_deterministic(self):
        r2 = Engine(CANONICAL, ReclaimFirstPolicy()).run()
        f2 = Engine(CANONICAL, FreezeFirstPolicy()).run()
        self.assertEqual(
            [s.free_mib for s in self.r.snapshots],
            [s.free_mib for s in r2.snapshots],
        )
        self.assertEqual(
            [s.free_mib for s in self.f.snapshots],
            [s.free_mib for s in f2.snapshots],
        )

    def test_comparison_conclusions_cover_required_topics(self):
        text = "\n".join(self.comp.conclusions)
        self.assertIn("停顿", text)
        self.assertIn("SLO", text)
        self.assertIn("只计一次", text)
        self.assertIn("解冻", text)
        self.assertIn("只能随进程退出释放", text)


class TestThawGate(unittest.TestCase):
    def test_thaw_waits_for_headroom_condition(self):
        import dataclasses

        scen = dataclasses.replace(CANONICAL, thaw_min_free_mib=10**9)
        f = Engine(scen, FreezeFirstPolicy()).run()
        # 余量阈值永远不满足 -> 整个窗口保持冻结，核对失败
        frozen = [p for p in f.pods if p.frozen]
        self.assertEqual(len(frozen), 2)
        self.assertTrue(all(p.thawed_at_s is None for p in frozen))
        fc = [c for c in f.checks if c.name == "freeze_lifecycle"][0]
        self.assertFalse(fc.passed)
        # 关键重启本身仍应达标（冻结动作不影响回收流水线）
        self.assertTrue(f.restart.deadline_met)


if __name__ == "__main__":
    unittest.main()
