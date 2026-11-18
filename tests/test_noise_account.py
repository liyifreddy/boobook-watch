"""Noise floor by memory reconciliation (H5, M3, L3, L4 of the independent review) and the free-card table.
WSL and many containers list no GPU process at all: an empty process list must never read as a clean card."""
import os
import time
import unittest
from unittest import mock

import test_noise as TN

from boobook_watch import board as B
from boobook_watch import noise as NZ
from boobook_watch import patrol as PT
from boobook_watch import watchdog as W


class Account(TN.Base):
    def run_eps(self, tr, n, used, apps, t=100.0, d=10.0):
        for i in range(n):
            self.ep("e%d" % i, t, t + d)
            for now in (t + d / 2, t + d + 0.5):
                gpu = [{"index": 0, "util": 50, "mem_mb": used, "mem_total_mb": 8188}]
                tr.tick(now, [0], gpu, list(apps), None, True, {1}, all_cards=[0])
            t += d + 1
        return t

    def test_nothing_listed_but_memory_used_is_unseen_not_clean(self):     # the WSL case
        tr = self.tracker()
        self.step(tr)
        self.run_eps(tr, 3, used=4100, apps=[])
        self.assertEqual(tr.baseline["quality"], "limited")
        m = NZ.marks(self.side(), ["e0", "e1", "e2"])
        self.assertEqual(m["clean"], [])
        self.assertEqual(sorted(m["unobserved"]), ["e0", "e1", "e2"])
        self.assertIn("unseen_gpu0", tr.open)

    def test_memory_nobody_listed_next_to_our_listed_step_is_foreign(self):
        tr = self.tracker()
        self.step(tr)
        self.run_eps(tr, 3, used=5000, apps=[{"pid": 1, "mem_mb": 2500, "gpu_index": 0}])
        self.assertIn("foreign_gpu0", tr.open)
        self.assertEqual(tr.open["foreign_gpu0"]["reasons"][0]["residual_mb"], 2000)
        m = NZ.marks(self.side(), ["e0"])
        self.assertIn("e0", m["marked"])

    def test_listed_memory_that_adds_up_is_clean_and_verified(self):
        tr = self.tracker()
        self.step(tr)
        self.run_eps(tr, 3, used=3000, apps=[{"pid": 1, "mem_mb": 2500, "gpu_index": 0}])
        self.assertEqual(tr.baseline["quality"], "verified")
        self.assertEqual(NZ.marks(self.side(), ["e0", "e1", "e2"])["clean"], ["e0", "e1", "e2"])

    def test_empty_server_card_with_small_floor_is_not_unseen(self):
        per = {0: {"ours": [], "confirmed_other": [], "unknown": []}}
        a = NZ.account([{"index": 0, "util": 0, "mem_mb": 300}], per, {0}, self.cfg)
        self.assertEqual(a[0]["state"], "clean")

    def test_episode_inside_a_gap_is_unobserved(self):                   # CX5
        tr = self.tracker()
        self.step(tr)
        t = self.run_eps(tr, 1, used=3000, apps=[{"pid": 1, "mem_mb": 2500, "gpu_index": 0}])
        tr2 = self.tracker()
        tr2.resume(t + 300)                                              # watchdog down for 5 minutes
        self.ep("gone", t + 10, t + 20)
        self.step(tr2)
        tr2.tick(t + 301, [0], [{"index": 0, "util": 5, "mem_mb": 3000}], [{"pid": 1, "mem_mb": 2500, "gpu_index": 0}],
                 None, True, {1}, all_cards=[0])
        m = NZ.marks(os.path.join(self.chome, NZ.SIDE), ["gone"])
        self.assertIn("gone", m["unobserved"])
        self.assertEqual(m["clean"], [])

    def test_require_pmon_does_not_keep_every_baseline_limited(self):    # L3
        self.cfg["noise"]["require_pmon"] = True
        tr = self.tracker()
        self.step(tr)
        self.run_eps(tr, 3, used=3000, apps=[{"pid": 1, "mem_mb": 2500, "gpu_index": 0}])
        self.assertEqual(tr.baseline["quality"], "verified")

    def test_slow_window_is_per_step(self):                              # L4
        tr = self.tracker()
        self.step(tr)
        ours = [{"pid": 1, "mem_mb": 2500, "gpu_index": 0}]
        t = self.run_eps(tr, 3, used=3000, apps=ours)
        self.assertEqual(tr.baseline["step"], "s1")
        st = {"name": "s2", "out": os.path.join(self.tmp, "out"), "episodes": {"file": self.prod, "id": ["episode_file"]}}
        tr.start_step(st, "rest", 1, [0])
        for i in range(3):                                               # another task, twice as long: not "slow"
            self.ep("f%d" % i, t, t + 20)
            tr.tick(t + 21, [0], [{"index": 0, "util": 50, "mem_mb": 3000}], ours, None, True, {1}, all_cards=[0])
            t += 21
        self.assertNotIn("slow", tr.open)


class OursByTag(unittest.TestCase):                                      # M3
    def test_tagged_processes_count_as_ours(self):
        wd = mock.Mock()
        wd.noise = mock.Mock()
        wd.noise.step = {"name": "s1"}
        wd.gpu, wd.gpu_apps, wd.gpu_err, wd.load, wd.gpus = [{"index": 0}], [], None, 1.0, [0]
        wd.need_gpus.return_value = [0]
        wd.tagged_procs.return_value = [424242]
        with mock.patch.object(W.P, "group_members", return_value=[]):
            W.Watchdog.noise_tick(wd, {"pid": 5}, {"name": "s1"})
        ours = wd.noise.tick.call_args[0][6]
        self.assertIn(424242, ours)


class GpuTable(TN.Base):
    def data(self):
        d = TN.Attribution.probe_data(self, None)
        d["gpu"] = [{"index": 0, "util": 60, "mem_mb": 3000, "mem_total_mb": 24000},     # our chain c1
                    {"index": 1, "util": 40, "mem_mb": 4000, "mem_total_mb": 24000},     # foreign, nothing listed
                    {"index": 2, "util": 0, "mem_mb": 10, "mem_total_mb": 24000},        # bad
                    {"index": 3, "util": 0, "mem_mb": 10, "mem_total_mb": 24000}]        # free
        d["gpu_apps"] = [{"pid": 7, "mem_mb": 2500, "visible": True, "ours": True, "chain": "c1", "step": "s1",
                          "gpu_index": 0}]
        d["bad_gpus"] = [2]
        return d

    def test_off_by_default_board_unchanged(self):
        self.assertFalse(self.cfg["board"]["gpu_table"])
        r = PT.judge_host("h", self.data(), None, [], self.cfg)
        self.assertNotIn("cards", r)
        rec = {"epoch": time.time(), "hosts": ["h"], "stop": [], "warn": [], "paras": [r["para"]], "cards": []}
        self.assertFalse(any("free" in x for x in B.render(rec, self.cfg)))

    def test_table_rows_and_total(self):
        self.cfg["board"]["gpu_table"] = True
        r = PT.judge_host("h", self.data(), None, [], self.cfg)
        rows = {c["gpu"]: c for c in r["cards"]}
        self.assertEqual(rows[0]["ours"], ["c1/s1"])
        self.assertEqual(rows[1]["foreign_mb"], 3500)     # 4000 - 500 floor, nothing listed
        self.assertTrue(rows[2]["bad"])
        self.assertEqual([g for g, c in rows.items() if c["free"]], [3])
        rec = {"epoch": time.time(), "hosts": ["h"], "stop": [], "warn": [], "paras": [r["para"]],
               "cards": [dict(c, host="h") for c in r["cards"]]}
        text = "\n".join(B.render(rec, self.cfg))
        self.assertIn("free: 1 of 4 cards (bad cards not counted: 1)", text)

    def test_our_chain_on_card_with_nothing_listed_cannot_be_split(self):
        self.cfg["board"]["gpu_table"] = True
        d = self.data()
        d["gpu_apps"] = []
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertTrue({c["gpu"]: c for c in r["cards"]}[0]["unseen"])
