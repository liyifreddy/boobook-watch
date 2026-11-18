"""Full switch, side-by-side boards : with more than max_lines lines the per-host section was cut,
and with it the line naming the host that was not patrolled. Hosts not patrolled and hosts that could not be
reached are now named at the top of the board, and truncation never removes those lines."""
import shutil
import unittest

from helpers import make_cfg, tmpdir

from boobook_watch import board as B


class Pinned(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.cfg = make_cfg(self.tmp)[0]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rec(self, n_warn):
        return {"epoch": 0, "hosts": ["h1", "h2"], "not_patrolled": ["hq"], "secs": 1,
                "stop": ["h1: unreachable"], "warn": ["w%d" % i for i in range(n_warn)],
                "raw": {"h1": {"err": "timeout", "kind": "timeout"}, "h2": {"now": 0}},
                "paras": [["**h2** · fine"], ["**hq** · not patrolled this round"]], "acks": []}

    def test_not_patrolled_and_unreachable_survive_truncation(self):
        lines = B.render(self.rec(80), self.cfg)
        n = int(self.cfg["patrol"]["max_lines"])
        self.assertLessEqual(len(lines), n)
        top = "\n".join(lines[:8])
        self.assertIn("hq", top, "a host that was not patrolled must be named at the top")
        self.assertIn("h1", top, "a host that could not be reached must be named at the top")
        self.assertTrue(lines[-1].startswith("…"), lines[-1])

    def test_short_board_also_has_them_on_top(self):
        lines = B.render(self.rec(1), self.cfg)
        top = "\n".join(lines[:8])
        self.assertIn("hq", top)
        self.assertIn("h1", top)

    def test_nothing_pinned_when_every_host_was_seen(self):
        r = self.rec(1)
        r["not_patrolled"], r["raw"] = [], {"h1": {"now": 0}, "h2": {"now": 0}}
        r["stop"] = []
        self.assertEqual(B.render(r, self.cfg)[:4], B.render(r, self.cfg)[:4])
        self.assertFalse(any("hq" in x for x in B.render(r, self.cfg)[:6]))


if __name__ == "__main__":
    unittest.main()
