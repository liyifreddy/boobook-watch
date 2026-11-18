"""Requirements from the team that runs it in production (before the watchdog replaces the one in use):
1 crash re-run (139 / 134 / SIGSEGV / SIGABRT, crash_retries default 3, plan and step override)
3 relay: board_latest, history by time, "local patrol has not run for X"
4 one machine, one line of work: two chains -> ⚠️ contention with owners
5 disk guard: per-disk thresholds; when low, name the disk and its biggest directories (report only)
6 a chain that ended long ago with unacknowledged alerts -> one ⚠️ "ack / deregister", not ⛔ forever
"""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

from helpers import ROOT, chain_dir, events, make_cfg, run_watchdog, status, tmpdir, write_plan

from boobook_watch import board as B
from boobook_watch import patrol as PT
from boobook_watch import probe as P


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flag(self, name):
        return os.path.join(self.out, name + ".DONE")

    def count(self):
        try:
            with open(os.path.join(self.out, "count")) as f:
                return len(f.read().split())
        except OSError:
            return 0


# ------------------------------------------------------------------ 1
class CrashRerun(Base):
    def crash_then_ok(self, how, crashes=1):
        """Crash `crashes` times (exit code or signal), then write the done flag."""
        return ("echo x >> {o}/count; if [ $(wc -l < {o}/count) -le {n} ]; then {how}; fi; touch {f}"
                .format(o=self.out, n=crashes, how=how, f=self.flag("s1")))

    def run_plan(self, cmd, **plan_kw):
        cfg, path = make_cfg(self.tmp)
        step = {"name": "s1", "cmd": cmd, "done": self.flag("s1")}
        step.update(plan_kw.pop("step", {}))
        p = {"chain": "cr", "gpus": [], "steps": [step]}
        p.update(plan_kw)
        rc, out = run_watchdog(path, write_plan(self.tmp, p), timeout=60)
        return cfg, status(cfg, "cr"), [e for e in events(cfg, "cr")]

    def test_each_crash_kind_is_rerun_unchanged(self):
        for how in ("exit 139", "exit 134", "kill -SEGV $$", "kill -ABRT $$"):
            with self.subTest(how=how):
                shutil.rmtree(os.path.join(self.tmp, "watch"), ignore_errors=True)
                for f in ("count", "s1.DONE"):
                    if os.path.exists(os.path.join(self.out, f)):
                        os.remove(os.path.join(self.out, f))
                cfg, st, ev = self.run_plan(self.crash_then_ok(how))
                self.assertEqual(self.count(), 2, how)
                self.assertEqual(st["results"], {"s1": "ok"})
                self.assertEqual([e["level"] for e in ev if e["kind"] == "rc139"], ["⚠️"])

    def test_default_is_three_reruns_then_stop_alert(self):
        cfg, st, ev = self.run_plan(self.crash_then_ok("exit 139", crashes=99))
        self.assertEqual(self.count(), 4, "1 run + 3 re-runs")
        self.assertEqual([e["level"] for e in ev if e["kind"] == "crash_exhausted"], ["⛔"])
        self.assertEqual(st["results"], {"s1": "fail"})

    def test_plan_and_step_override(self):
        self.run_plan(self.crash_then_ok("exit 139", crashes=99), crash_retries=1)
        self.assertEqual(self.count(), 2, "plan crash_retries 1")
        os.remove(os.path.join(self.out, "count"))
        shutil.rmtree(os.path.join(self.tmp, "watch"))
        self.run_plan(self.crash_then_ok("exit 139", crashes=99), crash_retries=5, step={"crash_retries": 0})
        self.assertEqual(self.count(), 1, "the step's own value wins over the plan's")
        os.remove(os.path.join(self.out, "count"))
        shutil.rmtree(os.path.join(self.tmp, "watch"))
        self.run_plan(self.crash_then_ok("exit 139", crashes=99), step={"no_retry139": True})
        self.assertEqual(self.count(), 1, "no_retry139 (v1 name) still switches it off")

    def test_other_exit_codes_are_not_rerun(self):
        cfg, st, ev = self.run_plan(self.crash_then_ok("exit 1"))
        self.assertEqual(self.count(), 1)
        self.assertIn("rc_nonzero", [e["kind"] for e in ev])


# ------------------------------------------------------------------ 3
def fake_probe(now, chains=(), disk=None):
    return {"now": now, "host": "h", "gpu": [{"index": 0, "util": 50, "mem_mb": 9000, "mem_total_mb": 24000}],
            "gpu_apps": [], "disk": disk or {}, "chains": list(chains), "loadavg": None, "procs": None}


class Relay(Base):
    def runner_for(self, data):
        def runner(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data).encode(), b"")
        return runner

    def relay_cfg(self, **relay):
        hosts = os.path.join(self.tmp, "hosts.tsv")
        with open(hosts, "w") as f:
            f.write("h\tyes\n")
        exp = os.path.join(self.tmp, "expect.tsv")
        open(exp, "w").close()
        return make_cfg(self.tmp, patrol={"hosts_file": hosts, "expect_file": exp}, relay=relay)[0]

    def test_board_latest_and_history_by_time(self):
        cfg = self.relay_cfg()
        od = os.path.join(self.tmp, "relay_out")
        for i in range(2):
            PT.run_round(cfg, mode="relay", runner=self.runner_for(fake_probe(int(time.time()))), out_dir=od,
                         append_board=True)
        self.assertTrue(os.path.exists(os.path.join(od, "board_latest.md")))
        hist = [f for f in os.listdir(os.path.join(od, "history")) if f.startswith("patrol_")]
        rounds = B.load_rounds(os.path.join(od, "history", hist[0]))
        self.assertEqual(len(rounds), 2)
        self.assertIsNotNone(B.pick(rounds, C_hm(rounds[0]["epoch"], cfg), cfg))

    def test_local_patrol_silence_is_on_the_relay_board(self):
        hb = os.path.join(self.tmp, "local_patrol.json")
        cfg = self.relay_cfg(local_heartbeat_file=hb, local_stale_min=60)
        od = os.path.join(self.tmp, "relay_out")
        with open(hb, "w") as f:
            json.dump({"epoch": int(time.time()) - 150 * 60}, f)           # 2.5 h ago
        PT.run_round(cfg, mode="relay", runner=self.runner_for(fake_probe(int(time.time()))), out_dir=od)
        with open(os.path.join(od, "last.json"), encoding="utf-8") as f:
            warn = json.load(f)["warn"]
        self.assertTrue(any("local patrol" in w and "2.5 h" in w for w in warn), warn)
        with open(hb, "w") as f:
            json.dump({"epoch": int(time.time()) - 60}, f)
        PT.run_round(cfg, mode="relay", runner=self.runner_for(fake_probe(int(time.time()))), out_dir=od)
        with open(os.path.join(od, "last.json"), encoding="utf-8") as f:
            self.assertFalse(any("local patrol" in w for w in json.load(f)["warn"]))
        os.remove(hb)
        PT.run_round(cfg, mode="relay", runner=self.runner_for(fake_probe(int(time.time()))), out_dir=od)
        with open(os.path.join(od, "last.json"), encoding="utf-8") as f:
            self.assertTrue(any("heartbeat" in w for w in json.load(f)["warn"]), "a missing heartbeat must be said, not silent")

    def test_local_round_pushes_its_heartbeat(self):
        dest = os.path.join(self.tmp, "pushed.json")
        hosts = os.path.join(self.tmp, "hosts.tsv")
        with open(hosts, "w") as f:
            f.write("h\tyes\n")
        exp = os.path.join(self.tmp, "expect.tsv")
        open(exp, "w").close()
        cfg = make_cfg(self.tmp, patrol={"hosts_file": hosts, "expect_file": exp, "heartbeat_push": ["cp", "{file}", dest]})[0]
        PT.run_round(cfg, runner=self.runner_for(fake_probe(int(time.time()))))
        with open(dest) as f:
            self.assertGreater(json.load(f)["epoch"], time.time() - 60)


def C_hm(ts, cfg):
    from boobook_watch import config as C
    return C.hm(ts, cfg, "%H:%M")


# ------------------------------------------------------------------ 4, 5, 6 (patrol judgement)
def chain(name, state, owner, hb, ev=(), gpus=(0,), alive=True):
    return {"dir": "/w/" + name, "watchdog_alive": alive, "step_alive": alive, "log_age_s": 10, "flags": [],
            "status": {"chain": name, "state": state, "state_code": state, "owner": owner, "heartbeat_epoch": hb,
                       "gpus_watched": list(gpus)}, "events": list(ev)}


class Judge(Base):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp, disks={"/": 1500, "/data": 5000})[0]
        self.now = int(time.time())

    def test_two_chains_on_one_machine_is_contention_with_owners(self):
        d = fake_probe(self.now, [chain("a", "running", "alice", self.now), chain("b", "running", "bob", self.now)])
        r = PT.judge_host("h", d, None, [], self.cfg)
        hit = [w for w in r["warn"] if "more than one chain" in w]
        self.assertEqual(len(hit), 1, r["warn"])
        self.assertIn("alice", hit[0])
        self.assertIn("bob", hit[0])
        d = fake_probe(self.now, [chain("a", "running", "alice", self.now), chain("b", "done", "bob", self.now)])
        self.assertFalse(any("more than one chain" in w for w in PT.judge_host("h", d, None, [], self.cfg)["warn"]))

    def test_foreign_process_contention_names_the_owner(self):
        d = fake_probe(self.now, [chain("a", "running", "alice", self.now)])
        d["gpu_apps"] = [{"pid": 1, "mem_mb": 7000, "visible": True, "ours": False}]
        d["procs"] = {"top": [], "cpu_pct_others": 0}
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertTrue(any("alice" in w and "contended" in w for w in r["warn"]), r["warn"])

    def test_system_and_data_disk_have_their_own_thresholds_and_biggest_dirs(self):
        disk = {"/": {"free_mb": 3000, "total_mb": 50000},
                "/data": {"free_mb": 3000, "total_mb": 500000,
                          "largest": {"top": [{"dir": "/data/out", "mb": 400000}], "partial": False}}}
        r = PT.judge_host("h", fake_probe(self.now, disk=disk), None, [], self.cfg)
        low = [x for x in r["stop"] if "MB left" in x]
        self.assertEqual(len(low), 1, "3000 MB is fine for / (1500) but low for /data (5000)")
        self.assertIn("/data", low[0])
        self.assertIn("/data/out", low[0])
        self.assertIn("nothing deleted", low[0])

    def test_probe_lists_biggest_dirs_only_when_low_and_deletes_nothing(self):
        big = os.path.join(self.tmp, "disk", "big")
        small = os.path.join(self.tmp, "disk", "small")
        os.makedirs(big)
        os.makedirs(small)
        with open(os.path.join(big, "f"), "wb") as f:
            f.write(os.urandom(3 * 1048576))
        with open(os.path.join(small, "f"), "wb") as f:
            f.write(b"x")
        res = P.largest_dirs(os.path.join(self.tmp, "disk"))
        self.assertEqual(res["top"][0]["dir"], big)
        self.assertGreaterEqual(res["top"][0]["mb"], 2)
        env = dict(os.environ, PYTHONPATH=ROOT)
        probe = os.path.join(ROOT, "boobook_watch", "probe.py")
        d = os.path.join(self.tmp, "disk")
        out = json.loads(subprocess.run([sys.executable, probe, "--cpu-sample", "0", "--gpu-backend", "none",
                                         "--disk", "%s=%d" % (d, 10 ** 12)], env=env, capture_output=True, text=True).stdout)
        self.assertEqual(out["disk"][d]["largest"]["top"][0]["dir"], big)
        out = json.loads(subprocess.run([sys.executable, probe, "--cpu-sample", "0", "--gpu-backend", "none",
                                         "--disk", "%s=1" % d], env=env, capture_output=True, text=True).stdout)
        self.assertNotIn("largest", out["disk"][d])
        self.assertTrue(os.path.exists(os.path.join(big, "f")) and os.path.exists(os.path.join(small, "f")))

    def test_watchdog_disk_alert_names_the_biggest_dirs(self):
        cfg, path = make_cfg(self.tmp)
        os.makedirs(os.path.join(self.tmp, "bulk"))
        with open(os.path.join(self.tmp, "bulk", "f"), "wb") as f:
            f.write(os.urandom(2 * 1048576))
        pp = write_plan(self.tmp, {"chain": "dl", "gpus": [], "disks": {self.tmp: 10 ** 12},
                                   "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")}]})
        p = subprocess.Popen([sys.executable, "-m", "boobook_watch.watchdog", "--config", path, "run", pp],
                             env=dict(os.environ, PYTHONPATH=ROOT), stdout=subprocess.DEVNULL)
        try:
            from helpers import wait_for
            self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(chain_dir(cfg, "dl"), "events.log")) and
                                     any(e["kind"] == "disk_low" for e in events(cfg, "dl")), 15))
            e = [e for e in events(cfg, "dl") if e["kind"] == "disk_low"][0]
            self.assertIn(os.path.join(self.tmp, "bulk"), e["what"])
        finally:
            open(os.path.join(chain_dir(cfg, "dl"), "STOP"), "w").close()
            p.wait(timeout=20)

    def test_long_ended_chain_with_unacked_alerts_is_one_warning_not_stop(self):
        ev = [{"level": "⛔", "kind": "chain_end_fail", "epoch": self.now - 3 * 3600, "text": "chain ended with failures"}]
        old = chain("night", "done_with_failures", "sess-42", self.now - 3 * 3600, ev, alive=False)
        r = PT.judge_host("h", fake_probe(self.now, [old]), None, [], self.cfg)
        self.assertFalse(any("chain ended with failures" in x for x in r["stop"]), r["stop"])
        hit = [w for w in r["warn"] if "deregister" in w]
        self.assertEqual(len(hit), 1, r["warn"])
        self.assertIn("sess-42", hit[0])
        fresh = chain("night", "done_with_failures", "sess-42", self.now - 60, ev, alive=False)
        r = PT.judge_host("h", fake_probe(self.now, [fresh]), None, [], self.cfg)
        self.assertTrue(any("chain ended with failures" in x for x in r["stop"]), "a fresh failure stays ⛔")


if __name__ == "__main__":
    unittest.main()
