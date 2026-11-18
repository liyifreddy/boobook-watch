"""Relay trusts terminal state only: the done flag (plus an empty GPU), never exit codes, log words or claim files.
Real watchdog processes, real step processes, a fake GPU file, fast ticks."""
import json
import os
import shutil
import subprocess
import time
import unittest

from helpers import (chain_dir, events, make_cfg, run_watchdog, set_gpu, start_watchdog, status, tmpdir, wait_for,
                     write_plan)

from boobook_watch.watchdog import step_succeeded


def assert_terminal_only(rule):
    """The acceptance rule must accept only (ended by itself AND done flag), with rc 0 or unknown."""
    assert rule(0, True, "exit")
    assert rule(None, True, "exit")             # adopted process: exit code unknown, flag decides
    assert not rule(0, False, "exit")           # rc 0 is not enough
    assert not rule(None, False, "exit")
    assert not rule(1, True, "exit")            # a known failure stays a failure
    assert not rule(139, False, "exit")
    assert not rule(None, True, "idle_stop")    # we stopped it: not done even if a flag appeared
    assert not rule(None, True, "stopped")


class Rule(unittest.TestCase):
    def test_rule(self):
        assert_terminal_only(step_succeeded)

    def test_rule_check_goes_red_on_naive_rules(self):
        for naive in (lambda rc, done, how: rc == 0,                       # trusts the exit code
                      lambda rc, done, how: done,                          # ignores how it ended
                      lambda rc, done, how: rc in (0, None)):              # trusts "process is gone"
            with self.assertRaises(AssertionError):
                assert_terminal_only(naive)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.cfg, self.cfg_path = make_cfg(self.tmp)
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self, name):
        return os.path.join(self.out, name + ".DONE")

    def plan(self, chain, steps, **kw):
        p = {"chain": chain, "gpus": [0], "steps": steps}
        p.update(kw)
        return write_plan(self.tmp, p)

    def test_rc0_and_success_words_without_flag_is_a_failure(self):
        pp = self.plan("words", [
            {"name": "s1", "cmd": "echo 'ALL DONE SUCCESS 100%'; exit 0", "done": self.flag("s1")},
            {"name": "s2", "cmd": "touch %s" % self.flag("s2"), "done": self.flag("s2")}])
        rc, out = run_watchdog(self.cfg_path, pp)
        self.assertEqual(rc, 0, out)
        st = status(self.cfg, "words")
        self.assertEqual(st["results"], {"s1": "fail", "s2": "ok"})
        self.assertIn("no_done", [e["kind"] for e in events(self.cfg, "words")])
        self.assertTrue(os.path.exists(os.path.join(chain_dir(self.cfg, "words"), "CHAIN_FAIL")))
        self.assertFalse(os.path.exists(os.path.join(chain_dir(self.cfg, "words"), "ALL_DONE")))

    def test_flag_makes_it_done_and_registers_first(self):
        pp = self.plan("ok", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}])
        run_watchdog(self.cfg_path, pp)
        ev = events(self.cfg, "ok")
        self.assertEqual(ev[0]["kind"], "register", "the first line must be the registration (= test alert)")
        self.assertEqual(status(self.cfg, "ok")["state"], "done")
        self.assertTrue(os.path.exists(os.path.join(chain_dir(self.cfg, "ok"), "ALL_DONE")))
        snaps = os.listdir(os.path.join(chain_dir(self.cfg, "ok"), "snapshots"))
        self.assertEqual(sorted(snaps), ["s1_end_try1.json", "s1_start_try1.json"])

    def test_next_step_waits_for_empty_gpu(self):
        marker = os.path.join(self.out, "s2_started")
        set_gpu(self.tmp, mem=5000)              # someone holds the GPU
        pp = self.plan("relay", [
            {"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1"), "gpu_check": False},
            {"name": "s2", "cmd": "touch %s %s" % (marker, self.flag("s2")), "done": self.flag("s2")}],
            empty_wait_min=10)
        p = start_watchdog(self.cfg_path, pp)
        try:
            self.assertTrue(wait_for(lambda: os.path.exists(self.flag("s1"))))
            self.assertTrue(wait_for(lambda: status(self.cfg, "relay").get("state") == "waiting_gpu", timeout=10))
            time.sleep(1.0)
            self.assertFalse(os.path.exists(marker), "s2 started while the GPU was busy")
            set_gpu(self.tmp, mem=0)
            self.assertEqual(p.wait(timeout=30), 0)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdout.close()
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(status(self.cfg, "relay")["state"], "done")

    def test_gpu_wait_times_out_and_says_so(self):
        set_gpu(self.tmp, mem=5000)
        pp = self.plan("busy", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}],
                       empty_wait_min=0.01)
        run_watchdog(self.cfg_path, pp)
        kinds = [e["kind"] for e in events(self.cfg, "busy")]
        self.assertIn("card_busy", kinds)
        self.assertEqual(status(self.cfg, "busy")["results"], {"s1": "ok"})

    def test_upstream_failure_does_not_block_but_needs_ok_skips(self):
        pp = self.plan("up", [
            {"name": "s1", "cmd": "exit 3", "done": self.flag("s1")},
            {"name": "s2", "cmd": "touch %s" % self.flag("s2"), "done": self.flag("s2"), "needs_ok": True},
            {"name": "s3", "cmd": "touch %s" % self.flag("s3"), "done": self.flag("s3")}])
        run_watchdog(self.cfg_path, pp)
        self.assertEqual(status(self.cfg, "up")["results"], {"s1": "fail", "s2": "skip", "s3": "ok"})

    def test_crash_is_rerun_unchanged_then_fallback(self):
        cnt = os.path.join(self.out, "count")
        cmd = ('n=$(cat %s 2>/dev/null || echo 0); echo $((n+1)) > %s; '
               '[ $n -ge 1 ] && touch %s; [ $n -ge 1 ] || kill -SEGV $$') % (cnt, cnt, self.flag("c1"))
        pp = self.plan("crash", [{"name": "c1", "cmd": cmd, "done": self.flag("c1")},
                                 {"name": "c2", "cmd": "kill -ABRT $$", "done": self.flag("c2"), "crash_retries": 1,
                                  "fallback": {"cmd": "touch %s" % self.flag("c2fb"), "done": self.flag("c2fb")}}])
        run_watchdog(self.cfg_path, pp)
        st = status(self.cfg, "crash")
        self.assertEqual(st["results"], {"c1": "ok", "c2": "fallback_ok"})
        kinds = [e["kind"] for e in events(self.cfg, "crash")]
        self.assertIn("rc139", kinds)
        self.assertIn("crash_exhausted", kinds)

    def test_legacy_state_words_for_v1_readers(self):
        cfg, path = make_cfg(self.tmp, watchdog={"legacy_state_words": True})
        pp = self.plan("legacy", [{"name": "s1", "cmd": "exit 1", "done": self.flag("s1"),
                                   "fallback": {"cmd": "touch %s" % self.flag("fb"), "done": self.flag("fb")}}])
        run_watchdog(path, pp)
        st = status(cfg, "legacy")
        self.assertEqual(st["state_code"], "done")
        self.assertTrue(st["state"].startswith("全部完成"), st["state"])      # what a v1 patrol expects

    def test_claim_or_registry_files_are_ignored(self):
        # a stale "claim" saying the GPU is taken until tomorrow must not block anything
        with open(os.path.join(self.tmp, "gpu_claims.tsv"), "w") as f:
            f.write("0\tsomeone\tuntil tomorrow\n")
        pp = self.plan("claims", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}])
        run_watchdog(self.cfg_path, pp)
        self.assertEqual(status(self.cfg, "claims")["state"], "done")

    def test_reused_pid_is_neither_adopted_nor_killed(self):
        stranger = subprocess.Popen(["sleep", "60"], start_new_session=True)
        try:
            d = os.path.join(self.cfg["watch_home"], "reuse", "pids")
            os.makedirs(d)
            with open(os.path.join(d, "s1.pid"), "w") as f:
                f.write("%d 1\n" % stranger.pid)          # same PID, wrong start time = a different process
            pp = self.plan("reuse", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}])
            run_watchdog(self.cfg_path, pp)
            self.assertNotIn("adopt", [e["kind"] for e in events(self.cfg, "reuse")])
            self.assertIsNone(stranger.poll(), "watchdog touched a process that is not its own")
            self.assertEqual(status(self.cfg, "reuse")["results"], {"s1": "ok"})
        finally:
            stranger.kill()
            stranger.wait()

    def test_sink_failure_is_recorded_not_fatal(self):
        cfg, path = make_cfg(self.tmp, notify={"sinks": [{"type": "webhook", "url": "http://127.0.0.1:9/x", "timeout_s": 2}]})
        pp = self.plan("sink", [{"name": "s1", "cmd": "exit 1", "done": self.flag("s1")}])
        rc, out = run_watchdog(path, pp)
        self.assertEqual(rc, 0, out)
        kinds = [e["kind"] for e in events(cfg, "sink")]
        self.assertIn("rc_nonzero", kinds)
        self.assertIn("notify_fail", kinds)


if __name__ == "__main__":
    unittest.main()
