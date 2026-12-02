"""内存账本与“共享缓存只计一次”的单元测试。"""

import unittest

from node_sim.engine import World, reclaim_all_clean
from node_sim.scenarios import CANONICAL


class TestAccounting(unittest.TestCase):
    def test_initial_identity_and_free(self):
        w = World(CANONICAL)
        # 64 系统 + 620 anon + 30 私有干净 + 140 共享干净 + 340 共享脏 = 1194
        self.assertAlmostEqual(w.free, 1240 - 1194, places=6)  # 46
        self.assertAlmostEqual(w.identity_error(), 0.0, places=9)
        inv = w.initial_inventory
        self.assertAlmostEqual(inv["anon_total_mib"], 620.0, places=6)
        self.assertAlmostEqual(inv["clean_total_mib"], 170.0, places=6)
        self.assertAlmostEqual(inv["cache_total_mib"], 510.0, places=6)

    def test_reclaim_clean_preserves_identity(self):
        w = World(CANONICAL)
        free_before = w.free
        priv, shared = reclaim_all_clean(w)
        self.assertAlmostEqual(priv, 30.0, places=6)
        self.assertAlmostEqual(shared, 140.0, places=6)
        self.assertAlmostEqual(w.free, free_before + 170.0, places=6)
        self.assertAlmostEqual(w.shared_clean, 0.0, places=6)
        self.assertTrue(all(p.clean_private == 0.0 for p in w.pods.values()))
        self.assertAlmostEqual(w.identity_error(), 0.0, places=9)
        # 共享脏页不在干净回收范围内，保持不动
        self.assertAlmostEqual(w.shared_dirty, 340.0, places=6)

    def test_shared_cache_is_single_ledger(self):
        w = World(CANONICAL)
        shared_pool = w.shared_clean + w.shared_dirty
        # 共享池是节点级单一账本，不进入任何 Pod 的私有缓存
        pod_private_sum = sum(p.clean_private for p in w.pods.values())
        self.assertAlmostEqual(shared_pool, 480.0, places=6)
        self.assertAlmostEqual(pod_private_sum, 30.0, places=6)
        # 朴素按 2 个消费者重复计账的虚增口径
        overstatement = shared_pool * (CANONICAL.shared_consumers - 1)
        self.assertAlmostEqual(overstatement, 480.0, places=6)

    def test_identity_holds_after_full_tick_flows(self):
        from node_sim.engine import Engine
        from node_sim.policies import ReclaimFirstPolicy

        result = Engine(CANONICAL, ReclaimFirstPolicy()).run()
        self.assertLessEqual(result.max_identity_err_mib, 1e-6)
        for snap in result.snapshots:
            self.assertGreaterEqual(snap.free_mib, -1e-6)
            total = (
                CANONICAL.system_reserved_mib
                + snap.free_mib
                + snap.anon_total_mib
                + snap.clean_private_total_mib
                + snap.shared_clean_mib
                + snap.shared_dirty_mib
            )
            self.assertAlmostEqual(total, CANONICAL.total_mib, places=5)


if __name__ == "__main__":
    unittest.main()
