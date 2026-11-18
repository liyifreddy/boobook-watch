"""Patrol judging: fixed probe data in, sentences out. No machines involved."""
import json
import os
import shutil
import subprocess
import time
import unittest

from helpers import make_cfg, tmpdir

from boobook_watch import board as B
from boobook_watch import patrol as PT


def chain(name="c1", state="running", **kw):
    now = int(time.time())
    s = {"chain": name, "state": state, "heartbeat_epoch": now, "watchdog_pid": 1, "step": "s1", "step_index": 1,
         "steps_total": 2, "step_log": "/data/x.log", "owner": "alice"}
    s.update(kw.pop("status", {}))
    c = {"dir": "/data/boobook/watch/" + name, "status": s, "watchdog_alive": True, "step_alive": True,
         "log_age_s": 10, "flags": [], "events": []}
    c.update(kw)
    return c


def data(chains=(), gpu_mem=8000, util=80, **kw):
    d = {"now": int(time.time()), "host": "h", "gpu": [{"index": 0, "util": util, "mem_mb": gpu_mem, "mem_total_mb": 24000}],
         "disk": {"/": {"free_mb": 50000, "total_mb": 100000}}, "chains": list(chains)}
    d.update(kw)
    return d


class Judge(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.cfg, _ = make_cfg(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def j(self, d, err=None, exp=(), kind=None):
        return PT.judge_host("gpu-a", d, err, list(exp), self.cfg, kind)

    def test_ended_chain_with_leftover_processes_is_stop(self):
        r = self.j(data([chain("c1", state="done")], tagged=[{"pid": 4242, "chain": "c1", "step": "s2"}]))
        self.assertTrue(any("4242" in x and "c1" in x for x in r["stop"]), r)

    def test_tagged_processes_without_a_chain_directory_are_stop(self):
        r = self.j(data([], tagged=[{"pid": 99, "chain": "chain26", "step": None}]))
        self.assertTrue(any("chain26" in x and "99" in x for x in r["stop"]), r)

    def test_our_own_gpu_process_without_a_watchdog_chain_is_stop(self):
        d = data([], gpu_apps=[{"pid": 7, "mem_mb": 3000, "visible": True, "ours": False,
                                "ours_by_user": True, "user": "root", "cmd": "python run_job.py"},
                               {"pid": 8, "mem_mb": 3000, "visible": True, "ours": True, "chain": "c1"}])
        r = self.j(d)
        self.assertTrue(any("run_job" in x for x in r["stop"]), r)
        self.assertFalse(any("c1" in x and "跑" in x for x in r["stop"]), r)

    def test_a_chain_with_stop_and_warn_alerts_is_named_once_for_ack(self):
        ev = [{"level": "⚠️", "kind": "rc139", "epoch": 1, "text": "crashed, re-running"},
              {"level": "⛔", "kind": "crash_exhausted", "epoch": 2, "text": "crashed 3 times"}]
        r = self.j(data([chain("c1", state="done_with_failures", events=ev)]))
        self.assertEqual(len(r["acks"]), 1, r["acks"])

    def test_healthy_is_silent(self):
        r = self.j(data([chain()]))
        self.assertEqual((r["stop"], r["warn"]), ([], []))

    def test_unreachable_names_the_likely_reason(self):
        r = self.j(None, "rc=255: Permission denied (publickey).", kind=PT.conn_kind("Permission denied (publickey)."))
        self.assertEqual(len(r["stop"]), 1)
        self.assertIn("authentication failed", r["stop"][0])
        self.assertIn("re-install the key", r["stop"][0])

    def test_conn_kinds(self):
        for text, k in (("Connection refused", "refused"), ("Connection timed out during banner exchange", "timeout"),
                        ("Could not resolve hostname x", "dns"), ("Host key verification failed.", "hostkey"),
                        ("Permission denied (publickey)", "auth"), ("weird", "other")):
            self.assertEqual(PT.conn_kind(text), k)

    def test_watchdog_dead_and_stale_log(self):
        r = self.j(data([chain(watchdog_alive=False, log_age_s=4000)]))
        self.assertEqual(len(r["stop"]), 2)
        self.assertTrue(any("watchdog process is gone" in s for s in r["stop"]))
        self.assertTrue(any("unchanged for" in s for s in r["stop"]))

    def test_legacy_status_words_are_understood(self):
        r = self.j(data([chain(state="跑着", watchdog_alive=False)]))
        self.assertTrue(any("watchdog process is gone" in s for s in r["stop"]))
        r = self.j(data([chain(state="全部完成（s1 走了退路）", watchdog_alive=False)], gpu_mem=0, util=0))
        self.assertFalse(any("watchdog process is gone" in s for s in r["stop"]))

    def test_disk_low(self):
        d = data([chain()])
        d["disk"]["/"]["free_mb"] = 900
        r = self.j(d)
        self.assertTrue(any("900 MB" in s for s in r["stop"]))

    def test_expected_but_missing(self):
        future = time.strftime("%H:%M", time.localtime(time.time() + 3600))
        r = self.j(data([]), exp=[{"host": "gpu-a", "chain": "nightly", "home": "/data/w", "plan_end": future, "owner": "bob"}])
        self.assertTrue(any("should be running" in s and "bob" in s for s in r["stop"]))
        past = time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() - 3600))
        r = self.j(data([]), exp=[{"host": "gpu-a", "chain": "nightly", "home": "/data/w", "plan_end": past, "owner": "bob"}])
        self.assertEqual(r["stop"], [])
        self.assertTrue(any("listed in expect" in s for s in r["warn"]))

    def test_idle_and_billed(self):
        r = self.j(data([chain(state="done")], gpu_mem=0, util=0))
        self.assertTrue(any("still billed" in s for s in r["warn"]))

    def test_unacked_alert_listed_until_ack(self):
        ev = [{"level": "⛔", "kind": "rc_nonzero", "epoch": 1, "text": "s1 failed"}]
        r = self.j(data([chain(state="done_with_failures", events=ev)]))
        self.assertTrue(any("s1 failed" in s for s in r["stop"]))
        ev.append({"level": "ACK", "kind": "ack", "epoch": 2})
        r = self.j(data([chain(state="done_with_failures", events=ev)]))
        self.assertFalse(any("s1 failed" in s for s in r["stop"]))

    def test_contention_from_other_processes(self):
        d = data([chain()], gpu_apps=[{"pid": 5, "mem_mb": 7000, "visible": True, "ours": False}],
                 loadavg=[30.0, 20.0, 10.0], ncpu=8, procs={"cpu_pct_others": 400.0, "top": []})
        r = self.j(d)
        w = [s for s in r["warn"] if "other load" in s]
        self.assertEqual(len(w), 1)
        for frag in ("GPU memory not ours", "CPU not ours", "load 30.0 on 8 CPUs", "alice"):
            self.assertIn(frag, w[0])

    def test_v1_probe_output_still_works(self):
        d = data([], gpu_mem=7000, apps=[{"pid": 5, "mem_mb": 7000, "cmd": "python"}])
        r = self.j(d)
        self.assertTrue(any("no watchdog chain" in s for s in r["warn"]))

    def test_board_is_capped(self):
        rec = {"epoch": int(time.time()), "hosts": ["a"], "stop": ["x"] * 100, "warn": [], "paras": [], "acks": []}
        lines = B.render(rec, self.cfg)
        self.assertEqual(len(lines), self.cfg["patrol"]["max_lines"])
        self.assertIn("more than", lines[-1])

    def test_round_with_fake_ssh(self):
        """Full round through run_round with a fake runner: board, last.json and history are written; exit code 2."""
        def runner(cmd, **kw):
            host = cmd[len(self.cfg["patrol"]["ssh"])]
            if host == "down":
                return subprocess.CompletedProcess(cmd, 255, b"", b"ssh: connect to host down port 22: Connection refused")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data([chain()])).encode(), b"")
        rc = PT.run_round(self.cfg, hosts=["up", "down"], runner=runner)
        self.assertEqual(rc, 2)
        out = self.cfg["patrol"]["out_dir"]
        with open(os.path.join(out, "board.md"), encoding="utf-8") as f:
            board = f.read()
        self.assertIn("connection refused", board)
        hist = os.listdir(os.path.join(out, "history"))
        self.assertEqual(len(hist), 1)
        rounds = B.load_rounds(os.path.join(out, "history", hist[0]))
        self.assertIn("down", B.timeline(rounds, self.cfg)[0])

    def test_zh_messages(self):
        cfg, _ = make_cfg(self.tmp, lang="zh")
        r = PT.judge_host("gpu-a", data([chain(watchdog_alive=False)]), None, [], cfg)
        self.assertIn("看门狗进程没了", r["stop"][0])


if __name__ == "__main__":
    unittest.main()
