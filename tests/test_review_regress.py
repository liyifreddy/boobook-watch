"""Regression tests from the first independent review's counterexamples (H5, M1, M3, M4, L1) that
test_review_fixes.py does not already cover. Each asserts the FIXED behaviour: red here = the problem is back."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import make_cfg, run_watchdog, status, write_plan
from test_intake import Base

from boobook_watch import first_episode as FE
from boobook_watch import noise as NZ
from boobook_watch import watchdog as WD


class H5GapAndUnknownNotClean(Base):
    def test_gap_over_episode_not_clean(self):
        p = os.path.join(self.tmp, NZ.SIDE)
        with open(p, "w") as f:
            f.write(json.dumps({"v": 1, "type": "episode", "episode_id": "e1", "gpu": [0], "t_start": 100.0,
                                "t_end": 200.0, "dur_s": 100.0, "timing": "exact"}) + "\n")
            f.write(json.dumps({"v": 1, "type": "gap", "t_start": 90.0, "t_end": 210.0, "why": "watchdog down"}) + "\n")
        self.assertNotIn("e1", NZ.marks(p, ["e1"])["clean"])

    def test_unknown_only_not_clean(self):
        cfg, _ = make_cfg(self.tmp, noise={"enabled": True})
        home = os.path.join(self.tmp, "ch")
        out = os.path.join(self.tmp, "out")
        os.makedirs(home)
        os.makedirs(out)
        epf = os.path.join(out, "eps.jsonl")
        tr = NZ.Tracker(cfg, "c", "c", home, cfg["watch_home"], "k1", k=2)
        tr.start_step({"name": "s1", "out": out, "episodes": {"file": epf, "id": ["episode_file"]}}, "rest", 1, [0])
        gpu = [{"index": 0, "util": 90, "mem_mb": 9000}]
        foreign = [{"pid": 999999, "gpu_index": 0, "mem_mb": 8000, "visible": False}]
        for i in range(4):
            t0 = 1000.0 + i * 10
            tr.tick(t0 + 5, [0], gpu, foreign, None, True, {os.getpid()})
            with open(epf, "a") as f:
                f.write(json.dumps({"episode_file": "e%d" % i, "t_start": t0, "t_end": t0 + 9}) + "\n")
            tr.tick(t0 + 9.5, [0], gpu, foreign, None, True, {os.getpid()})
        self.assertEqual(NZ.marks(os.path.join(out, NZ.SIDE), ["e0", "e1", "e2", "e3"])["clean"], [])


class M3SetsidChildIsOurs(Base):
    def test_tagged_setsid_child_counts_as_ours_on_the_watchdog_path(self):
        child = subprocess.Popen(["setsid", "sleep", "30"], env=dict(os.environ, BOOBOOK_CHAIN="c", BOOBOOK_STEP="s1"))
        try:
            time.sleep(0.3)
            w = object.__new__(WD.Watchdog)
            w.chain = "c"
            ours = {os.getpid()} | set(w.tagged_procs())       # what noise_tick passes as "ours"
            self.assertIn(child.pid, ours)
            per = NZ.classify([{"pid": child.pid, "gpu_index": 0, "mem_mb": 3000}], [0], ours)
            self.assertEqual(per[0]["confirmed_other"], [])
            self.assertEqual(len(per[0]["ours"]), 1)
        finally:
            child.kill()
            child.wait()


class L1EmptyRulesRefused(Base):
    def test_empty_first_episode_require_refused(self):
        cfg, _ = make_cfg(self.tmp, watchdog={"first_episode_require": []})
        self.assertIn("first_episode_require", FE.bad_rules(cfg) or "")

    def test_default_rules_still_fine(self):
        cfg, _ = make_cfg(self.tmp)
        self.assertIsNone(FE.bad_rules(cfg))


class M4SigkillIsCrash(Base):
    def test_minus9_reruns(self):
        cfg, cfg_path = make_cfg(self.tmp)
        flag = os.path.join(self.tmp, "k.done")
        cnt = os.path.join(self.tmp, "k.count")
        cmd = "%s -c \"import os,signal; open('%s','a').write('x'); os.kill(os.getpid(), signal.SIGKILL)\"" % (sys.executable, cnt)
        plan = {"chain": "c11", "owner": "a", "gpus": [], "crash_retries": 2,
                "steps": [{"name": "s1", "cmd": cmd, "done": flag}]}
        run_watchdog(cfg_path, write_plan(self.tmp, plan), timeout=90)
        with open(cnt) as f:
            self.assertGreater(len(f.read()), 1)


class M1FallbackDoneTilde(Base):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=".boobook_test_", dir=os.path.expanduser("~"))   # "~/" must reach it

    def test_fallback_done_tilde_found(self):
        cfg, cfg_path = make_cfg(self.tmp)
        rel = os.path.relpath(self.tmp, os.path.expanduser("~"))
        plan = {"chain": "c12", "owner": "a", "gpus": [], "crash_retries": 0,
                "steps": [{"name": "s1", "cmd": "exit 1", "done": "~/" + rel + "/s1.done",
                           "fallback": {"cmd": "touch %s/fb.done" % self.tmp, "done": "~/" + rel + "/fb.done"}}]}
        run_watchdog(cfg_path, write_plan(self.tmp, plan), timeout=60)
        self.assertEqual(status(cfg, "c12")["results"]["s1"], "fallback_ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
