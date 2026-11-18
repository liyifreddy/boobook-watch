"""Negative cases from the independent review (must be fixed before the watchdog replaces the one in use).
Each test reproduces one failure the review found; on the version before the fix they go red.

1 start entry point (plan path, remote home, config to the machine, start reports failure, expect kept)
2 an unreadable GPU is never "empty"
3 restart: adopt our own live process first; done flag + live group is not "finished"
4 crash re-run / fallback pass STOP, disk and GPU checks again
5 one display time zone, carried to the machine (plus legacy_state_words)
6 unreadable disk paths and failed writes (disk full) are reported, never silent, never a crash
"""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import ROOT, chain_dir, events, make_cfg, set_gpu, start_watchdog, status, tmpdir, wait_for, write_plan

from boobook_watch import config as C
from boobook_watch import patrol as PT
from boobook_watch import probe as P
from boobook_watch import up as UP
from boobook_watch import watchdog as W


def kinds(cfg, chain):
    try:
        return [e["kind"] for e in events(cfg, chain)]
    except OSError:
        return []


class Base(unittest.TestCase):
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
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            try:
                p.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self, name):
        return os.path.join(self.out, name + ".DONE")

    def plan(self, chain, steps, **kw):
        p = {"chain": chain, "gpus": [0], "steps": steps, "owner": "tester"}   # up refuses a plan without one
        p.update(kw)
        return write_plan(self.tmp, p)

    def wd(self, cfg_path, plan_path):
        p = start_watchdog(cfg_path, plan_path)
        self.procs.append(p)
        return p

    def stop(self, cfg, chain, p):
        open(os.path.join(chain_dir(cfg, chain), "STOP"), "w").close()
        p.wait(timeout=20)

    def counter(self, name):
        try:
            with open(os.path.join(self.out, name)) as f:
                return len(f.read().split())
        except OSError:
            return 0


# ------------------------------------------------------------------ 1
class UpEntry(Base):
    def run_up(self, cfg_path, plan_path, start_rc=0, start_out="watchdog started\n"):
        calls, copied = [], {}

        def runner(cmd, **kw):
            calls.append(list(cmd))
            if cmd[0] == "scp" and cmd[-2].endswith(".config.json"):
                with open(cmd[-2], encoding="utf-8") as f:
                    copied["cfg"] = json.load(f)
            if cmd[0] == "ssh" and " start " in cmd[-1]:
                return subprocess.CompletedProcess(cmd, start_rc, start_out, "boom" if start_rc else "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            rc = UP.main(["--config", cfg_path, "gpu-a", plan_path], runner=runner)
        return rc, calls, copied

    def setUp(self):
        super().setUp()
        self.expect = os.path.join(self.tmp, "expect.tsv")
        self.cfg, self.cfg_path = make_cfg(self.tmp, display_tz="Europe/Madrid", up={"code_dir": "~/boobook/code"},
                                           watchdog={"legacy_state_words": True},
                                           patrol={"expect_file": self.expect, "hosts_cmd": "cat /private/inventory"},
                                           notify={"sinks": [{"type": "email", "enabled": True, "password_env": "X"}]})
        self.pp = self.plan("c", [{"name": "s1", "cmd": "true", "done": self.flag("s1")}], plan_end="08:30")

    def test_plan_path_has_one_suffix_and_remote_home_expands(self):
        rc, calls, _ = self.run_up(self.cfg_path, self.pp)
        self.assertEqual(rc, 0)
        start = [c for c in calls if c[0] == "ssh" and " start " in c[-1]][0][-1]
        self.assertIn("start plans/c.json", start)
        self.assertNotIn(".json.json", start)
        self.assertNotIn("'~/", start, "a quoted ~ is not expanded by the remote shell")
        self.assertIn('"$HOME"/', start)
        plan_scp = [c for c in calls if c[0] == "scp" and c[-2] == self.pp][0]
        self.assertTrue(plan_scp[-1].endswith(":boobook/code/plans/c.json"), plan_scp[-1])

    def test_machine_gets_its_config(self):
        rc, calls, copied = self.run_up(self.cfg_path, self.pp)
        start = [c for c in calls if c[0] == "ssh" and " start " in c[-1]][0][-1]
        self.assertIn("--config plans/c.config.json", start)
        rc_ = copied.get("cfg")
        self.assertIsNotNone(rc_, "no config was copied to the machine")
        self.assertEqual(rc_["display_tz"], "Europe/Madrid")
        self.assertTrue(rc_["watchdog"]["legacy_state_words"])
        self.assertEqual(rc_["watch_home"], self.cfg["watch_home"])
        self.assertEqual(rc_["disks"], self.cfg["disks"])
        self.assertNotIn("relay", rc_)
        self.assertNotIn("notify", rc_, "notify secrets stay on the user's computer by default")
        self.assertNotIn("hosts_cmd", rc_.get("patrol", {}))

    def test_machine_config_gets_this_computers_zone_when_unset(self):
        cfg, path = make_cfg(self.tmp, display_tz=None, patrol={"expect_file": self.expect})
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        try:
            _, _, copied = self.run_up(path, self.pp)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.assertEqual(copied["cfg"]["display_tz"], "Asia/Tokyo")

    def test_plan_without_owner_is_refused(self):
        pp = write_plan(self.tmp, {"chain": "noowner", "gpus": [0], "plan_end": "08:30",
                                   "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")}]})
        rc, calls, sent = self.run_up(self.cfg_path, pp)
        self.assertEqual(rc, 2)
        rows = PT.read_expect(self.expect, self.cfg)
        self.assertEqual([(r["host"], r["chain"]) for r in rows], [("gpu-a", "noowner")],
                         "a refused plan is registered once, so the board shows the attempt")
        self.assertTrue(rows[0]["note"].startswith("[refused]"), rows[0])
        self.assertIn("owner", rows[0]["note"])
        self.assertEqual(calls, [], "nothing is copied to the machine")

    def test_failed_start_keeps_the_expect_row(self):
        rc, _, _ = self.run_up(self.cfg_path, self.pp, start_rc=2, start_out="⛔ did not register\n")
        self.assertEqual(rc, 2)
        rows = PT.read_expect(self.expect, self.cfg)
        self.assertEqual([(r["host"], r["chain"]) for r in rows], [("gpu-a", "c")],
                         "a chain whose start failed must stay in the expect list so the patrol reports it missing")

    def test_plan_end_is_stored_absolute(self):
        self.run_up(self.cfg_path, self.pp)
        pe = PT.read_expect(self.expect, self.cfg)[0]["plan_end"]
        self.assertRegex(pe, r"^\d{4}-\d\d-\d\dT08:30:00[+-]\d\d:\d\d$", "HH:MM must be resolved once, with date and offset")


class StartReportsFailure(Base):
    def test_start_returns_nonzero_when_the_watchdog_dies_early(self):
        cfg, path = make_cfg(self.tmp)
        pp = write_plan(self.tmp, {"chain": "broken", "gpus": [0], "owner": "tester"})   # no "steps"
        env = dict(os.environ, PYTHONPATH=ROOT, BOOBOOK_START_WAIT="5")
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", path, "start", pp],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("⛔", r.stdout)

    def test_start_succeeds_only_after_registration(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.plan("good", [{"name": "s1", "cmd": "sleep 30", "done": self.flag("s1")}], gpus=[])
        env = dict(os.environ, PYTHONPATH=ROOT, BOOBOOK_START_WAIT="15")
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", path, "start", pp],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout)
        st = status(cfg, "good")
        self.assertTrue(P.pid_alive(st["watchdog_pid"]))
        open(os.path.join(chain_dir(cfg, "good"), "STOP"), "w").close()
        self.assertTrue(wait_for(lambda: not P.pid_alive(st["watchdog_pid"]), 20))

    def test_start_refuses_unreadable_disk(self):
        cfg, path = make_cfg(self.tmp, disks={os.path.join(self.tmp, "no_such_disk"): 1})
        pp = self.plan("nodisk", [{"name": "s1", "cmd": "true", "done": self.flag("s1")}], gpus=[])
        env = dict(os.environ, PYTHONPATH=ROOT, BOOBOOK_START_WAIT="5")
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", path, "start", pp],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("no_such_disk", r.stdout)


# ------------------------------------------------------------------ 2
class GpuUnknown(Base):
    def gpu_file(self, gpus):
        with open(os.path.join(self.tmp, "fake_gpu.json"), "w") as f:
            json.dump({"gpus": gpus, "apps": []}, f)

    def test_empty_readout_does_not_start_a_gpu_step(self):
        cfg, path = make_cfg(self.tmp)
        self.gpu_file([])
        pp = self.plan("noread", [{"name": "s1", "cmd": "echo x >> %s/count; touch %s" % (self.out, self.flag("s1")),
                                   "done": self.flag("s1")}])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "gpu_unknown" in kinds(cfg, "noread"), 10))
        time.sleep(0.6)
        self.assertEqual(self.counter("count"), 0, "started a GPU step without any GPU readout")
        self.assertEqual(status(cfg, "noread")["state_code"], "waiting_gpu")
        set_gpu(self.tmp, mem=0)                       # readout back: the step starts
        self.assertTrue(wait_for(lambda: self.counter("count") == 1, 10))
        p.wait(timeout=20)

    def test_other_gpu_readable_is_not_enough(self):
        cfg, path = make_cfg(self.tmp)
        self.gpu_file([{"index": 1, "util": 0, "mem_mb": 0, "mem_total_mb": 24000}])
        pp = self.plan("wrongcard", [{"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}])
        self.assertEqual(W.Watchdog(pp, cfg).gpu_state({"name": "s1"})[0], "unknown")
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "gpu_unknown" in kinds(cfg, "wrongcard"), 10))
        time.sleep(0.5)
        self.assertEqual(self.counter("count"), 0)
        self.stop(cfg, "wrongcard", p)

    def test_explicit_cpu_only_runs_without_readout(self):
        cfg, path = make_cfg(self.tmp)
        self.gpu_file([])
        pp = self.plan("cpu", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}], gpus=[])
        p = self.wd(path, pp)
        p.wait(timeout=20)
        self.assertEqual(status(cfg, "cpu")["results"], {"s1": "ok"})

    def test_start_after_policy_is_explicit_and_loud(self):
        cfg, path = make_cfg(self.tmp, watchdog={"gpu_unknown_policy": "start_after", "gpu_unknown_wait_min": 0.01})
        self.gpu_file([])
        pp = self.plan("after", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}])
        p = self.wd(path, pp)
        p.wait(timeout=20)
        ev = events(cfg, "after")
        self.assertIn("gpu_unknown_start", [e["kind"] for e in ev])
        self.assertEqual([e["level"] for e in ev if e["kind"] == "gpu_unknown_start"], ["⛔"])

    def test_bad_policy_is_a_config_error(self):
        with self.assertRaises(SystemExit):
            make_cfg(self.tmp, watchdog={"gpu_unknown_policy": "whatever"})


# ------------------------------------------------------------------ 3
class Recovery(Base):
    def live_step(self, cfg, chain, step, mode=None, tryno=None):
        """A process of a previous watchdog run, still alive, with a matching PID file."""
        p = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.procs.append(p)
        self.assertTrue(wait_for(lambda: P.proc_start(p.pid) is not None, 5))
        d = os.path.join(chain_dir(cfg, chain), "pids")
        os.makedirs(d, exist_ok=True)
        extra = (" %s %d" % (mode, tryno)) if mode else ""
        with open(os.path.join(d, step + ".pid"), "w") as f:
            f.write("%d %s%s\n" % (p.pid, P.proc_start(p.pid), extra))
        return p

    def test_live_step_is_adopted_before_waiting_for_the_gpu(self):
        cfg, path = make_cfg(self.tmp)
        set_gpu(self.tmp, mem=8000)                     # our own step holds the GPU
        live = self.live_step(cfg, "re", "s1")
        pp = self.plan("re", [{"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "adopt" in kinds(cfg, "re"), 5), "waited for its own GPU job before adopting it")
        self.assertNotEqual(status(cfg, "re")["state_code"], "waiting_gpu")
        open(self.flag("s1"), "w").close()
        live.kill()
        live.wait()
        p.wait(timeout=20)
        self.assertEqual(status(cfg, "re")["results"], {"s1": "ok"})
        self.assertEqual(self.counter("count"), 0)

    def test_done_flag_with_live_group_is_watched_to_the_end(self):
        cfg, path = make_cfg(self.tmp)
        open(self.flag("s1"), "w").close()               # flag already written, process still running
        live = self.live_step(cfg, "rd", "s1")
        pp = self.plan("rd", [{"name": "s1", "cmd": "true", "done": self.flag("s1")}])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "adopt" in kinds(cfg, "rd"), 5))
        self.assertNotIn("skip_done", kinds(cfg, "rd"))
        time.sleep(0.5)
        self.assertIsNone(p.poll(), "the chain ended while its step process was still alive")
        live.kill()
        live.wait()
        p.wait(timeout=20)
        self.assertEqual(status(cfg, "rd")["results"], {"s1": "ok"})

    def test_adopted_fallback_is_judged_by_the_fallback_flag(self):
        cfg, path = make_cfg(self.tmp)
        live = self.live_step(cfg, "rf", "s1", mode="fallback", tryno=2)
        pp = self.plan("rf", [{"name": "s1", "cmd": "exit 1", "done": self.flag("s1"),
                               "fallback": {"cmd": "echo x >> %s/fbrun" % self.out, "done": self.flag("s1_fb")}}])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "adopt" in kinds(cfg, "rf"), 5))
        open(self.flag("s1_fb"), "w").close()
        live.kill()
        live.wait()
        p.wait(timeout=20)
        self.assertEqual(status(cfg, "rf")["results"], {"s1": "fallback_ok"})
        self.assertEqual(self.counter("fbrun"), 0, "the adopted fallback was judged by the main flag and run again")


# ------------------------------------------------------------------ 4
class RetryGuards(Base):
    def crash_once_then(self, cfg, chain, first_action, plan_extra=None):
        cmd = ("echo x >> {o}/count; if [ $(wc -l < {o}/count) -eq 1 ]; then {act}; exit 139; fi; touch {f}"
               .format(o=self.out, act=first_action, f=self.flag("s1")))
        return self.plan(chain, [{"name": "s1", "cmd": cmd, "done": self.flag("s1")}], **(plan_extra or {}))

    def test_disk_low_blocks_the_crash_rerun(self):
        cfg, path = make_cfg(self.tmp)
        pp = os.path.join(self.tmp, "plan_rd.json")
        low = json.dumps({"chain": "rd", "gpus": [0], "disks": {self.tmp: 10 ** 12}})
        pp = self.crash_once_then(cfg, "rd", "python3 -c \"import json;p=json.load(open('%s'));p['disks']={'%s': 10**12};"
                                  "json.dump(p,open('%s','w'))\"" % (pp, self.tmp, pp))
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "rc139" in kinds(cfg, "rd"), 10))
        time.sleep(0.8)
        self.assertEqual(self.counter("count"), 1, "the crash re-run started although the disk was low")
        self.assertEqual(status(cfg, "rd")["state_code"], "waiting_disk")
        with open(pp, encoding="utf-8") as f:
            plan = json.load(f)
        plan["disks"] = {self.tmp: 1}
        with open(pp, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        p.wait(timeout=20)
        self.assertEqual(self.counter("count"), 2)
        self.assertEqual(status(cfg, "rd")["results"], {"s1": "ok"})
        del low

    def test_busy_gpu_after_crash_blocks_the_rerun(self):
        cfg, path = make_cfg(self.tmp)
        gf = os.path.join(self.tmp, "fake_gpu.json")
        pp = self.crash_once_then(cfg, "rb", "echo '{\"gpus\":[{\"index\":0,\"util\":90,\"mem_mb\":9000,\"mem_total_mb\":24000}],"
                                  "\"apps\":[]}' > %s" % gf)
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "rc139" in kinds(cfg, "rb"), 10))
        time.sleep(0.8)
        self.assertEqual(self.counter("count"), 1, "the crash re-run started on a GPU still held by a leftover")
        self.assertEqual(status(cfg, "rb")["state_code"], "waiting_gpu")
        set_gpu(self.tmp, mem=0)
        p.wait(timeout=20)
        self.assertEqual(self.counter("count"), 2)

    def test_stop_at_the_retry_boundary_starts_nothing(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.crash_once_then(cfg, "rs", "touch %s" % os.path.join(chain_dir(cfg, "rs"), "STOP"))
        p = self.wd(path, pp)
        p.wait(timeout=20)
        self.assertEqual(self.counter("count"), 1, "a new try started after STOP was written")
        self.assertEqual(status(cfg, "rs")["state_code"], "stopped")

    def test_fallback_also_waits_for_the_disk(self):
        cfg, path = make_cfg(self.tmp)
        pp = os.path.join(self.tmp, "plan_rfb.json")
        set_low = ("python3 -c \"import json;p=json.load(open('%s'));p['disks']={'%s': 10**12};json.dump(p,open('%s','w'))\""
                   % (pp, self.tmp, pp))
        pp = self.plan("rfb", [{"name": "s1", "cmd": set_low + "; exit 1", "done": self.flag("s1"),
                                "fallback": {"cmd": "echo x >> %s/fb; touch %s" % (self.out, self.flag("fb")),
                                             "done": self.flag("fb")}}])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "rc_nonzero" in kinds(cfg, "rfb"), 10))
        time.sleep(0.8)
        self.assertEqual(self.counter("fb"), 0, "the fallback started although the disk was low")
        self.stop(cfg, "rfb", p)


# ------------------------------------------------------------------ 5
class TimeZone(Base):
    def test_detect_iana_zone(self):
        self.assertEqual(C.detect_local_tz({"TZ": "Asia/Tokyo"}, "/nonexistent", "/nonexistent"), "Asia/Tokyo")
        self.assertIsNone(C.detect_local_tz({"TZ": "CET-1"}, "/nonexistent", "/nonexistent"))
        z = os.path.join(self.tmp, "usr", "share", "zoneinfo", "Europe")
        os.makedirs(z)
        open(os.path.join(z, "Madrid"), "w").close()
        lt = os.path.join(self.tmp, "localtime")
        os.symlink(os.path.join(z, "Madrid"), lt)
        self.assertEqual(C.detect_local_tz({}, lt, "/nonexistent"), "Europe/Madrid")
        tzf = os.path.join(self.tmp, "timezone")
        with open(tzf, "w") as f:
            f.write("America/New_York\n")
        self.assertEqual(C.detect_local_tz({}, "/nonexistent", tzf), "America/New_York")

    def test_init_fills_zone_and_never_overwrites(self):
        p = os.path.join(self.tmp, "boobook.json")
        self.assertEqual(C.init_config(p, tz="Europe/Madrid"), "Europe/Madrid")
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["display_tz"], "Europe/Madrid")
        with self.assertRaises(SystemExit):
            C.init_config(p, tz="Asia/Tokyo")
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["display_tz"], "Europe/Madrid")

    def test_bad_zone_fails_at_load_without_suggesting_empty(self):
        with self.assertRaises(SystemExit) as cm:
            make_cfg(self.tmp, display_tz="Mars/Olympus")
        self.assertNotIn("leave display_tz empty", str(cm.exception))

    def test_same_instant_same_text_on_every_machine(self):
        cfg, path = make_cfg(self.tmp, display_tz="Europe/Madrid")
        code = "from boobook_watch import config as C; print(C.hm(1762250000, C.load(%r)))" % path
        outs = set()
        for tz in ("Asia/Shanghai", "UTC", "America/Los_Angeles"):
            env = dict(os.environ, TZ=tz, PYTHONPATH=ROOT)
            outs.add(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.strip())
        self.assertEqual(len(outs), 1, outs)
        self.assertIn("CET", outs.pop(), "human times must name the zone")

    def test_machine_zone_differs_note_once_and_status_offsets(self):
        cfg, path = make_cfg(self.tmp, display_tz="Europe/Madrid")
        pp = self.plan("tzc", [{"name": "s1", "cmd": "touch %s" % self.flag("s1"), "done": self.flag("s1")}], gpus=[],
                       plan_end="08:30")
        env = dict(os.environ, TZ="Asia/Shanghai", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", path, "run", pp], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(kinds(cfg, "tzc").count("tz_differs"), 1)
        st = status(cfg, "tzc")
        off = C.to_dt(st["heartbeat_epoch"], cfg).strftime("%z")
        self.assertTrue(st["heartbeat"].endswith(off[:3] + ":" + off[3:]))
        self.assertEqual(C.to_dt(st["plan_end_epoch"], cfg).strftime("%H:%M"), "08:30",
                         "a time without offset is read in display_tz, not in the machine's zone")

    def test_bad_time_is_none_not_a_crash(self):
        cfg = {"display_tz": "Europe/Madrid"}
        self.assertIsNone(C.parse_time("25:99", cfg))
        with self.assertRaises(ValueError):
            C.parse_time_strict("25:99", cfg)
        cfg2, _ = make_cfg(self.tmp)
        data = {"now": int(time.time()), "gpu": [], "disk": {}, "chains": []}
        r = PT.judge_host("h", data, None, [{"host": "h", "chain": "x", "home": "/w", "plan_end": "25:99", "owner": ""}], cfg2)
        self.assertTrue(r["stop"])

    def test_legacy_words_reach_status_through_the_machine_config(self):
        cfg, path = make_cfg(self.tmp, display_tz="Europe/Madrid", watchdog={"legacy_state_words": True})
        rpath = os.path.join(self.tmp, "remote.json")
        with open(rpath, "w", encoding="utf-8") as f:
            json.dump(C.remote_config(cfg), f)
        rcfg = C.load(rpath)
        pp = self.plan("lg", [{"name": "s1", "cmd": "sleep 30", "done": self.flag("s1")}], gpus=[])
        p = self.wd(rpath, pp)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(chain_dir(rcfg, "lg"), "status.json"))
                                 and status(rcfg, "lg").get("state_code") == "running", 10))
        st = status(rcfg, "lg")
        self.assertEqual((st["state"], st["state_code"]), ("跑着", "running"))
        self.stop(rcfg, "lg", p)


# ------------------------------------------------------------------ 6
class DiskAndWrites(Base):
    def test_unreadable_disk_path_is_reported(self):
        d = P.disks([os.path.join(self.tmp, "nope")])
        self.assertIn(os.path.join(self.tmp, "nope"), d, "a missing guarded path must not vanish from the result")
        self.assertIsNone(d[os.path.join(self.tmp, "nope")]["free_mb"])
        cfg, _ = make_cfg(self.tmp)
        data = {"now": int(time.time()), "gpu": [], "chains": [], "disk": d}
        r = PT.judge_host("h", data, None, [], cfg)
        self.assertTrue(any("nope" in x for x in r["stop"]))

    def test_unreadable_disk_blocks_new_steps(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.plan("nod", [{"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}], gpus=[],
                       disks={os.path.join(self.tmp, "nope"): 1})
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "disk_low" in kinds(cfg, "nod"), 10))
        time.sleep(0.5)
        self.assertEqual(self.counter("count"), 0)
        self.stop(cfg, "nod", p)

    def test_home_disk_reserve_blocks_new_steps(self):
        cfg, path = make_cfg(self.tmp, watchdog={"home_min_free_mb": 10 ** 12})
        pp = self.plan("hm", [{"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}], gpus=[])
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: "disk_low" in kinds(cfg, "hm"), 10))
        time.sleep(0.5)
        self.assertEqual(self.counter("count"), 0)
        self.stop(cfg, "hm", p)

    def test_write_failure_does_not_crash_and_is_on_stderr(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.plan("full", [{"name": "s1", "cmd": "true", "done": self.flag("s1")}], gpus=[])
        w = W.Watchdog(pp, cfg)
        os.makedirs(w.events_path)                      # events.log cannot be opened: like ENOSPC, an OSError on write
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            w.alert("⛔", "x", "what", "did", "todo")    # must not raise
        self.assertIn("events.log", err.getvalue())
        self.assertIsNotNone(w.io_err)

    def test_write_failure_end_to_end_blocks_and_exits_nonzero(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.plan("full2", [{"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}], gpus=[])
        os.makedirs(os.path.join(chain_dir(cfg, "full2"), "events.log"))
        p = self.wd(path, pp)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(chain_dir(cfg, "full2"), "status.json"))
                                 and status(cfg, "full2").get("io_error"), 10))
        time.sleep(0.5)
        self.assertEqual(self.counter("count"), 0, "a new step started while the chain directory could not be written")
        self.assertIsNone(p.poll(), "the watchdog crashed on a write failure")
        self.stop(cfg, "full2", p)
        self.assertNotEqual(p.returncode, 0)


class TildeDone(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fallback_done_with_tilde_is_expanded_like_the_step_done(self):
        """A fallback that wrote "~/x/fb.DONE" was judged "no done flag" (found trying examples/local)."""
        plan = write_plan(self.tmp, {"chain": "tilde", "gpus": [], "owner": "tester", "steps": [
            {"name": "s1", "cmd": "false", "done": "~/boobook-tilde-test/s1.DONE",
             "fallback": {"cmd": "true", "done": "~/boobook-tilde-test/fb.DONE"}}]})
        cfg, _ = make_cfg(self.tmp)
        st = W.Watchdog(plan, cfg=cfg).steps[0]
        home = os.path.expanduser("~")
        self.assertEqual(st["done"], os.path.join(home, "boobook-tilde-test", "s1.DONE"))
        self.assertEqual(st["fallback"]["done"], os.path.join(home, "boobook-tilde-test", "fb.DONE"))


if __name__ == "__main__":
    unittest.main()
