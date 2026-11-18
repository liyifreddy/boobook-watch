"""Deadlines (no_new_after / hard_stop_at), marker-driven release, an outside job resumed once,
and the optional patrol checks (CPU-quiet stuck, output rate, CUDA_VISIBLE_DEVICES mismatch, flock).
Every one of them is off by default; each block also checks that "off" changes nothing."""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone

from helpers import ROOT, chain_dir, events, make_cfg, run_watchdog, status, tmpdir, write_plan

from boobook_watch import external as X
from boobook_watch import patrol as PT
from boobook_watch import probe as P
from boobook_watch import release as R


def at(sec):
    return (datetime.now(timezone.utc) + timedelta(seconds=sec)).isoformat()


class Deadlines(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.cfg, self.cfg_path = make_cfg(self.tmp, watchdog={"tick_s": 0.1, "kill_grace_s": 1})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self, n):
        return os.path.join(self.out, n + ".DONE")

    def test_no_new_after_lets_the_running_step_finish_and_starts_nothing_new(self):
        envf = os.path.join(self.out, "env.txt")
        s1 = 'echo "$BOOBOOK_STOP_NEW" > %s; sleep 3; echo x > %s' % (envf, self.flag("s1"))
        plan = write_plan(self.tmp, {"chain": "nn", "gpus": [], "owner": "t", "no_new_after": at(1),
                                     "steps": [{"name": "s1", "cmd": s1, "done": self.flag("s1")},
                                               {"name": "s2", "cmd": "echo x > %s" % self.flag("s2"), "done": self.flag("s2")}]})
        rc, out = run_watchdog(self.cfg_path, plan, timeout=60)
        self.assertEqual(rc, 0, out)
        d = chain_dir(self.cfg, "nn")
        self.assertTrue(os.path.exists(self.flag("s1")), "the running step must be allowed to finish\n" + out)
        self.assertFalse(os.path.exists(self.flag("s2")), "no new step after no_new_after\n" + out)
        self.assertTrue(os.path.exists(os.path.join(d, "STOP_NEW")))
        self.assertTrue(os.path.exists(os.path.join(d, "STOPPED")), out)
        self.assertFalse(os.path.exists(os.path.join(d, "CHAIN_FAIL")))
        with open(envf) as f:
            self.assertEqual(f.read().strip(), os.path.join(d, "STOP_NEW"))
        self.assertTrue(any(e["kind"] == "no_new_after" for e in events(self.cfg, "nn")))
        self.assertTrue(status(self.cfg, "nn")["deadlines"]["no_new_after"]["passed"])

    def test_no_new_after_passed_but_every_step_done_is_all_done(self):
        s1 = "sleep 2; echo x > %s" % self.flag("s1")
        plan = write_plan(self.tmp, {"chain": "nn2", "gpus": [], "owner": "t", "no_new_after": at(1),
                                     "steps": [{"name": "s1", "cmd": s1, "done": self.flag("s1")}]})
        rc, out = run_watchdog(self.cfg_path, plan, timeout=60)
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.exists(os.path.join(chain_dir(self.cfg, "nn2"), "ALL_DONE")), out)

    def test_hard_stop_at_stops_the_step_and_its_leftovers_then_writes_stopped(self):
        pidf = os.path.join(self.out, "child.pid")
        s1 = "setsid sleep 120 & echo $! > %s; sleep 120" % pidf
        plan = write_plan(self.tmp, {"chain": "hs", "gpus": [], "owner": "t", "hard_stop_at": at(2),
                                     "steps": [{"name": "s1", "cmd": s1, "done": self.flag("s1")}]})
        t0 = time.time()
        rc, out = run_watchdog(self.cfg_path, plan, timeout=60)
        self.assertEqual(rc, 0, out)
        self.assertLess(time.time() - t0, 40, out)
        d = chain_dir(self.cfg, "hs")
        self.assertTrue(os.path.exists(os.path.join(d, "STOPPED")), out)
        with open(os.path.join(d, "STOP")) as f:
            self.assertIn("hard_stop_at", f.read())
        with open(pidf) as f:
            child = int(f.read())
        self.assertFalse(P.pid_alive(child), "the setsid child must be gone too")
        self.assertTrue(any(e["kind"] == "hard_stop_at" for e in events(self.cfg, "hs")))

    def test_without_deadlines_nothing_changes(self):
        envf = os.path.join(self.out, "env.txt")
        s1 = 'echo "[${BOOBOOK_STOP_NEW-unset}]" > %s; echo x > %s' % (envf, self.flag("s1"))
        plan = write_plan(self.tmp, {"chain": "off", "gpus": [], "owner": "t",
                                     "steps": [{"name": "s1", "cmd": s1, "done": self.flag("s1")}]})
        rc, out = run_watchdog(self.cfg_path, plan, timeout=60)
        self.assertEqual(rc, 0, out)
        d = chain_dir(self.cfg, "off")
        self.assertTrue(os.path.exists(os.path.join(d, "ALL_DONE")))
        self.assertFalse(os.path.exists(os.path.join(d, "STOP_NEW")))
        self.assertNotIn("deadlines", status(self.cfg, "off"))
        with open(envf) as f:
            self.assertEqual(f.read().strip(), "[unset]")


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.box = os.path.join(self.tmp, "box")
        os.makedirs(self.box)
        self.marker = os.path.join(self.box, "RELEASE_READY")
        self.did = os.path.join(self.tmp, "stopped.txt")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, **rel):
        r = {"enabled": True, "markers": [self.marker], "cmd": "echo stopped > %s" % self.did,
             "log": os.path.join(self.tmp, "release.log"), "interval_s": 0.1}
        r.update(rel)
        return make_cfg(self.tmp, release=r)

    def test_off_by_default(self):
        cfg, path = make_cfg(self.tmp)
        self.assertFalse(cfg["release"]["enabled"])
        self.assertEqual(R.main(["--config", path, "--once"]), 2)

    def test_no_marker_nothing_happens(self):
        cfg, _ = self.cfg()
        self.assertEqual(R.Release(cfg).round(), "none")
        self.assertFalse(os.path.exists(self.did))

    def test_marker_then_stop_command_and_released(self):
        cfg, path = self.cfg(verify_cmd='test "$BOOBOOK_MARKER" = %s' % self.marker)
        open(self.marker, "w").close()
        self.assertEqual(R.main(["--config", path, "--once"]), 0)
        self.assertTrue(os.path.exists(self.did))
        self.assertTrue(os.path.exists(os.path.join(self.box, "RELEASED")))

    def test_file_written_after_marker_blocks(self):
        cfg, _ = self.cfg()
        open(self.marker, "w").close()
        t = time.time() - 60
        os.utime(self.marker, (t, t))
        with open(os.path.join(self.box, "late.txt"), "w") as f:
            f.write("x")
        self.assertEqual(R.Release(cfg).round(), "waiting")
        self.assertFalse(os.path.exists(self.did))

    def test_verify_failing_blocks(self):
        cfg, _ = self.cfg(verify_cmd="false")
        open(self.marker, "w").close()
        self.assertEqual(R.Release(cfg).round(), "waiting")
        self.assertFalse(os.path.exists(self.did))

    def test_no_cmd_only_waits(self):
        cfg, _ = self.cfg(cmd=None)
        open(self.marker, "w").close()
        self.assertEqual(R.Release(cfg).round(), "waiting")
        with open(cfg["release"]["log"]) as f:
            self.assertIn(self.marker, f.read())

    def test_destroy_command_refused(self):
        _, path = self.cfg(cmd="vastai destroy instance 1")
        open(self.marker, "w").close()
        self.assertEqual(R.main(["--config", path, "--once"]), 2)


class External(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.tag = "ext_" + uuid.uuid4().hex[:10]
        self.done = os.path.join(self.tmp, "job.DONE")
        self.cfg, self.path = make_cfg(self.tmp, external={"enabled": True, "tick_s": 0.1,
                                                           "state_dir": os.path.join(self.tmp, "ext")})

    def tearDown(self):
        for pid in X.find(self.tag, self.tag):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def spec(self):
        return {"name": self.tag, "cmd": "echo %s > /dev/null; sleep 60" % self.tag, "done": self.done, "match": self.tag}

    def test_off_by_default(self):
        cfg, path = make_cfg(self.tmp)
        self.assertFalse(cfg["external"]["enabled"])
        sp = os.path.join(self.tmp, "s.json")
        with open(sp, "w") as f:
            json.dump(self.spec(), f)
        self.assertEqual(X.main(["--config", path, "--once", sp]), 2)

    def test_dead_job_resumed_once_then_reported(self):
        x = X.External(self.spec(), self.cfg)
        self.assertEqual(x.tick(), "missing", "one look is not enough to call it dead")
        self.assertEqual(x.tick(), "resumed")
        time.sleep(0.5)
        pids = X.find(self.tag, self.tag)
        self.assertTrue(pids, "the resumed job must be running")
        self.assertEqual(x.tick(), "alive")
        for p in pids:
            try:
                os.killpg(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.3)
        self.assertEqual(x.tick(), "missing")
        self.assertEqual(x.tick(), "gave_up")
        with open(os.path.join(self.tmp, "ext", self.tag, "events.log")) as f:
            kinds = [json.loads(ln.split("\t", 1)[1])["kind"] for ln in f]
        self.assertEqual(kinds.count("ext_resumed"), 1)
        self.assertIn("ext_gave_up", kinds)

    def test_done_flag_ends_watch(self):
        open(self.done, "w").close()
        self.assertEqual(X.External(self.spec(), self.cfg).tick(), "done")


def chain(**kw):
    s = {"chain": "c1", "state": "running", "heartbeat_epoch": int(time.time()), "watchdog_pid": 1, "step": "s1",
         "step_index": 1, "steps_total": 1, "step_log": "/data/x.log", "owner": "alice"}
    c = {"dir": "/data/w/c1", "status": s, "watchdog_alive": True, "step_alive": True, "log_age_s": 10,
         "flags": [], "events": []}
    c.update(kw)
    return c


def data(chains=(), **kw):
    d = {"now": int(time.time()), "host": "h", "gpu": [{"index": 0, "util": 80, "mem_mb": 8000, "mem_total_mb": 24000}],
         "disk": {"/": {"free_mb": 50000, "total_mb": 100000}}, "chains": list(chains)}
    d.update(kw)
    return d


class PatrolOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def judge(self, d, **pc):
        cfg, _ = make_cfg(self.tmp, patrol=pc)
        return PT.judge_host("h", d, None, [], cfg)

    def test_quiet_log_with_cpu_moving_is_not_stuck(self):
        r = self.judge(data([chain(log_age_s=4000, step_cpu_delta=50, step_cpu_sample_s=20)]), stale_needs_cpu=True)
        self.assertFalse(r["stop"], r)

    def test_quiet_log_and_no_cpu_is_stuck(self):
        r = self.judge(data([chain(log_age_s=4000, step_cpu_delta=0, step_cpu_sample_s=20)]), stale_needs_cpu=True)
        self.assertEqual(len(r["stop"]), 1, r)
        self.assertIn("20", r["stop"][0])

    def test_cpu_check_off_keeps_the_old_sentence(self):
        a = self.judge(data([chain(log_age_s=4000, step_cpu_delta=50)]))
        b = self.judge(data([chain(log_age_s=4000)]))
        self.assertEqual(a["stop"], b["stop"])
        self.assertEqual(len(a["stop"]), 1)

    def test_rate_line_and_drop(self):
        c = chain(rate={"recent": 1, "before": 10, "window_min": 60})
        r = self.judge(data([c]), rate=True)
        self.assertTrue(any("10" in p and "60" in p for p in r["para"]), r)
        self.assertEqual(len(r["warn"]), 1, r)
        off = self.judge(data([c]))
        self.assertFalse(off["warn"])
        self.assertEqual(len(off["para"]), len(r["para"]) - 1)

    def test_cvd_mismatch(self):
        apps = [{"pid": 4242, "mem_mb": 3000, "gpu_index": 0, "visible": True, "ours": True, "cvd": "1", "cvd_mismatch": True}]
        on = self.judge(data(gpu_apps=apps), cvd_check=True)["warn"]
        off = self.judge(data(gpu_apps=apps))["warn"]
        self.assertEqual(len(on), len(off) + 1, on)
        self.assertTrue(any("4242" in w and "CUDA_VISIBLE_DEVICES" in w for w in on))

    def test_probe_args_only_when_switched_on(self):
        cfg, _ = make_cfg(self.tmp)
        base = PT.probe_cmd(cfg, "h", ["/w"], "stdin")
        for f in ("--stuck-cpu", "--rate", "--cvd"):
            self.assertNotIn(f, base)
        cfg, _ = make_cfg(self.tmp, patrol={"stale_needs_cpu": True, "rate": True, "cvd_check": True})
        on = PT.probe_cmd(cfg, "h", ["/w"], "stdin")
        for f in ("--stuck-cpu", "--rate", "--cvd"):
            self.assertIn(f, on)

    def test_flock_skips_an_overlapping_round(self):
        out = os.path.join(self.tmp, "po")
        os.makedirs(out)
        _, path = make_cfg(self.tmp, patrol={"flock": True, "out_dir": out})
        with open(os.path.join(out, "patrol.lock"), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            self.assertEqual(PT.main(["--config", path, "--hosts", "nohost"]), 0)
        self.assertFalse(os.path.exists(os.path.join(out, "board.md")), "the overlapping round must not run")


class ProbeOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_out_rate_counts_two_windows(self):
        now = time.time()
        for i, age in enumerate((60, 120, 4000, 5000, 9000)):
            f = os.path.join(self.tmp, "e%d" % i, "RC")
            os.makedirs(os.path.dirname(f))
            open(f, "w").close()
            os.utime(f, (now - age, now - age))
        c = {"status": {"rate": {"glob": os.path.join(self.tmp, "*", "RC"), "window_min": 60}}}
        P.out_rate([c], now)
        self.assertEqual(c["rate"], {"recent": 2, "before": 2, "window_min": 60})

    def test_cvd_check_reads_the_process_environment(self):
        p = subprocess.Popen(["sleep", "30"], env=dict(os.environ, CUDA_VISIBLE_DEVICES="1"))
        try:
            time.sleep(0.2)
            apps = [{"pid": p.pid, "gpu_index": 0, "visible": True}, {"pid": p.pid, "gpu_index": 1, "visible": True}]
            P.cvd_check(apps)
            self.assertTrue(apps[0]["cvd_mismatch"])
            self.assertFalse(apps[1]["cvd_mismatch"])
        finally:
            p.kill()
            p.wait()

    def test_stuck_cpu_measures_a_busy_and_an_idle_group(self):
        busy = subprocess.Popen([sys.executable, "-c", "while True: pass"], start_new_session=True)
        idle = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            cs = [{"status": {"step_pid": busy.pid}, "step_alive": True}, {"status": {"step_pid": idle.pid}, "step_alive": True}]
            P.stuck_cpu(cs, 1.0)
            self.assertGreater(cs[0]["step_cpu_delta"], 0)
            self.assertEqual(cs[1]["step_cpu_delta"], 0)
        finally:
            for p in (busy, idle):
                p.kill()
                p.wait()


if __name__ == "__main__":
    unittest.main()
