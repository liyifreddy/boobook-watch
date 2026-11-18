"""A step that leaves a process behind (setsid / daemonised) must not still be
running when the next step starts. The chain-end sweep alone is too late: the next step would
fight it for the card (seen in practice: a runner kept computing at 23 % GPU next to the next chain).
"""
import os
import signal
import shutil
import time
import unittest

from helpers import events, make_cfg, run_watchdog, start_watchdog, status, tmpdir, wait_for, write_plan


class StepBoundaryResidue(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            for kill in (lambda: os.killpg(p.pid, signal.SIGKILL), p.kill):
                try:
                    kill()
                except OSError:
                    pass
            try:
                p.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self, name):
        return os.path.join(self.out, name + ".DONE")

    def test_next_step_never_sees_a_leftover_from_the_previous_one(self):
        pidf = os.path.join(self.out, "child.pid")
        seen = os.path.join(self.out, "saw.txt")
        # step 1: start a child in its own session (so killpg of the step misses it) and exit 0
        s1 = ("setsid sleep 120 & echo $! > %s; echo x > %s" % (pidf, self.flag("s1")))
        # step 2: record whether that child is still alive when this step runs
        s2 = ('if kill -0 "$(cat %s)" 2>/dev/null; then echo alive > %s; else echo dead > %s; fi; echo x > %s'
              % (pidf, seen, seen, self.flag("s2")))
        plan = write_plan(self.tmp, {"chain": "resid", "gpus": [], "owner": "tester",
                                     "steps": [{"name": "s1", "cmd": s1, "done": self.flag("s1")},
                                               {"name": "s2", "cmd": s2, "done": self.flag("s2")}]})
        cfg, cfg_path = make_cfg(self.tmp, watchdog={"tick_s": 0.1, "kill_grace_s": 1})
        rc, out = run_watchdog(cfg_path, plan, timeout=90)
        self.assertEqual(rc, 0, out)
        with open(seen) as f:
            saw = f.read().strip()
        self.assertEqual(saw, "dead", "the next step saw the previous step's left-over process alive\n" + out)
        ev = [e for e in events(cfg, "resid") if e.get("kind") == "step_residue"]
        self.assertTrue(ev, "the leftover was killed quietly; it must be written down\n" + out)

    def test_no_new_step_starts_when_a_leftover_could_not_be_killed(self):
        """gate() is the one place every launch goes through; a survivor of an earlier attempt
        sets residue_block and gate() must refuse - even if continue_on_fail is on."""
        from boobook_watch import watchdog as W
        plan = write_plan(self.tmp, {"chain": "resid3", "gpus": [], "owner": "tester",
                                     "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")},
                                               {"name": "s2", "cmd": "true", "done": self.flag("s2")}]})
        cfg, _ = make_cfg(self.tmp, watchdog={"tick_s": 0.1, "kill_grace_s": 1})
        wd = W.Watchdog(plan, cfg=cfg)
        step = wd.steps[0]
        self.assertTrue(wd.gate(0, step), "a clean chain launches normally")
        wd.residue_block = True
        self.assertFalse(wd.gate(0, step), "with a survivor of an earlier attempt no new step may start")

    def test_a_process_that_takes_a_moment_to_die_after_sigkill_is_not_stuck(self):
        """A GPU process needs seconds to exit after SIGKILL (driver teardown; seen on a real card). Checking
        right after the signal reported it as surviving SIGKILL and stopped the chain."""
        from unittest import mock
        from boobook_watch import watchdog as W
        plan = write_plan(self.tmp, {"chain": "resid4", "gpus": [], "owner": "tester",
                                     "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")}]})
        cfg, _ = make_cfg(self.tmp, watchdog={"tick_s": 0.1, "kill_grace_s": 2})
        wd = W.Watchdog(plan, cfg=cfg)
        killed_at = []

        def fake_kill(pid, sig):
            if sig == signal.SIGKILL:
                killed_at.append(time.time())

        def fake_alive(pid):            # ignores SIGTERM; gone 0.6 s after SIGKILL
            return not killed_at or time.time() - killed_at[0] < 0.6
        with mock.patch.object(wd, "tagged_procs", return_value=[999999]), \
                mock.patch.object(W.os, "kill", fake_kill), mock.patch.object(W.P, "pid_alive", fake_alive):
            left = wd.sweep("s1", "test")
        self.assertEqual(left, [], "the process died 0.6 s after SIGKILL; it must not count as stuck")
        ev = [e for e in events(cfg, "resid4") if e.get("kind") == "step_residue"]
        self.assertTrue(ev and "SIGKILL for 1" in ev[-1]["did"], ev)


if __name__ == "__main__":
    unittest.main()
