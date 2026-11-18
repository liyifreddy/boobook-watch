"""Two differences found by the first old/new side-by-side patrol on a real machine:
1 the patrol connected to every host named in the expect file, not only the hosts it was given;
  hosts that are only in the expect file get one board line and are not contacted
2 GPU memory whose PID cannot be matched on the machine (containers report host PIDs) was counted as
  "someone else's" and raised contention while our own step was the only GPU user; it is now "unidentified"
  and only reported when none of our chains is running on that machine
"""
import json
import os
import shutil
import subprocess
import time
import unittest

from helpers import make_cfg, tmpdir

from boobook_watch import patrol as PT


def probe_data(now, chains=(), apps=()):
    return {"now": now, "host": "h", "gpu": [{"index": 0, "util": 50, "mem_mb": 3000, "mem_total_mb": 48000}],
            "gpu_apps": list(apps), "disk": {}, "chains": list(chains), "loadavg": [1.0, 1.0, 1.0], "ncpu": 128,
            "procs": {"top": [], "cpu_pct_others": 0}}


def chain(name, state, owner, hb):
    return {"dir": "/w/" + name, "watchdog_alive": True, "step_alive": True, "log_age_s": 10, "flags": [],
            "status": {"chain": name, "state": state, "state_code": state, "owner": owner, "heartbeat_epoch": hb,
                       "gpus_watched": [0]}, "events": []}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.now = int(time.time())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ 1
class OnlyListedHosts(Base):
    def cfg(self):
        hosts = os.path.join(self.tmp, "hosts.tsv")
        with open(hosts, "w") as f:
            f.write("h\tyes\tthe one we were given\noff\tno\tswitched off\n")
        exp = os.path.join(self.tmp, "expect.tsv")
        plan_end = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.now + 3600))
        with open(exp, "w") as f:
            f.write("h\tc1\t\t%s\talice\t\n" % plan_end)
            f.write("other\tc2\t\t%s\tbob\t\n" % plan_end)        # running somewhere we were not asked to look
            f.write("off\tc3\t\t%s\tcarol\t\n" % plan_end)
        return make_cfg(self.tmp, patrol={"hosts_file": hosts, "expect_file": exp,
                                          "out_dir": os.path.join(self.tmp, "out")})[0]

    def test_expect_only_hosts_are_listed_not_contacted(self):
        cfg = self.cfg()
        contacted = []

        def runner(cmd, **kw):
            contacted.append([a for a in cmd if a in ("h", "other", "off")])
            data = probe_data(self.now, [chain("c1", "running", "alice", self.now)])
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data).encode(), b"")

        PT.run_round(cfg, runner=runner)
        with open(os.path.join(cfg["patrol"]["out_dir"], "last.json"), encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual(contacted, [["h"]], "only the listed host may be contacted")
        self.assertEqual(rec["hosts"], ["h"])
        with open(os.path.join(cfg["patrol"]["out_dir"], "board.md"), encoding="utf-8") as f:
            board = f.read()
        for h in ("other", "off"):
            self.assertIn(h, board, "a host that is only in the expect file must still be named on the board")
        line = [ln for ln in board.splitlines() if "other" in ln]
        self.assertTrue(any("not patrolled" in ln for ln in line), line)
        self.assertFalse(any("other" in s for s in rec["stop"]), "a host we did not look at is not ⛔")

    def test_explicit_host_list_is_also_the_whole_list(self):
        cfg = self.cfg()
        contacted = []

        def runner(cmd, **kw):
            contacted.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(probe_data(self.now)).encode(), b"")

        PT.run_round(cfg, hosts=["off"], runner=runner)
        self.assertEqual(len(contacted), 1)
        self.assertIn("off", contacted[0])


# ------------------------------------------------------------------ 2
class UnidentifiedGpuMemory(Base):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp)[0]

    def test_unmatched_pid_is_not_contention_while_our_chain_runs(self):
        d = probe_data(self.now, [chain("a", "running", "alice", self.now)],
                       [{"pid": 4242, "mem_mb": 2870, "visible": False, "ours": False}])
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertFalse(any("contended" in w for w in r["warn"]), r["warn"])
        self.assertTrue(any("unidentified" in p for p in r["para"]), r["para"])

    def test_unmatched_pid_is_reported_when_nothing_of_ours_runs(self):
        d = probe_data(self.now, [chain("a", "done", "alice", self.now)],
                       [{"pid": 4242, "mem_mb": 2870, "visible": False, "ours": False}])
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertTrue(any("no watchdog chain is running" in w for w in r["warn"]), r["warn"])

    def test_a_visible_foreign_process_is_still_contention(self):
        d = probe_data(self.now, [chain("a", "running", "alice", self.now)],
                       [{"pid": 4242, "mem_mb": 7000, "visible": True, "ours": False}])
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertTrue(any("alice" in w and "contended" in w for w in r["warn"]), r["warn"])



# ------------------------------------------------------------------ third review, item 4: per GPU
def two_gpus(d):
    d["gpu"] = [{"index": 0, "util": 50, "mem_mb": 3000, "mem_total_mb": 48000},
                {"index": 1, "util": 50, "mem_mb": 2870, "mem_total_mb": 48000}]
    return d


class PerGpu(Base):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp)[0]

    def test_unknown_memory_on_a_gpu_without_our_chain_warns(self):
        d = two_gpus(probe_data(self.now, [chain("ours0", "running", "alice", self.now)],
                                [{"pid": 999999, "mem_mb": 2870, "visible": False, "ours": False, "gpu_index": 1}]))
        r = PT.judge_host("h", d, None, [], self.cfg)
        hit = [w for w in r["warn"] if "no watchdog chain is running" in w]
        self.assertEqual(len(hit), 1, r["warn"])
        self.assertIn("GPU 1", hit[0])

    def test_unknown_memory_on_our_chains_gpu_is_quiet(self):
        d = two_gpus(probe_data(self.now, [chain("ours0", "running", "alice", self.now)],
                                [{"pid": 999999, "mem_mb": 2870, "visible": False, "ours": False, "gpu_index": 0}]))
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertFalse(any("no watchdog chain" in w or "contended" in w for w in r["warn"]), r["warn"])
        self.assertTrue(any("unidentified" in p for p in r["para"]), r["para"])

    def test_gpu_unknown_on_a_multi_gpu_machine_is_not_assumed_ours(self):
        d = two_gpus(probe_data(self.now, [chain("ours0", "running", "alice", self.now)],
                                [{"pid": 999999, "mem_mb": 2870, "visible": False, "ours": False}]))
        r = PT.judge_host("h", d, None, [], self.cfg)
        self.assertTrue(any("no watchdog chain is running" in w for w in r["warn"]), r["warn"])

    def test_no_chain_at_all_and_visible_foreign_still_warn(self):
        d = two_gpus(probe_data(self.now, [], [{"pid": 999999, "mem_mb": 2870, "visible": False, "ours": False, "gpu_index": 1}]))
        self.assertTrue(any("no watchdog chain is running" in w for w in PT.judge_host("h", d, None, [], self.cfg)["warn"]))
        d = two_gpus(probe_data(self.now, [chain("ours0", "running", "alice", self.now)],
                                [{"pid": 4242, "mem_mb": 7000, "visible": True, "ours": False, "gpu_index": 0}]))
        self.assertTrue(any("contended" in w for w in PT.judge_host("h", d, None, [], self.cfg)["warn"]))

    def test_probe_keeps_which_gpu_a_process_is_on(self):
        from unittest import mock
        from boobook_watch import probe as P
        answers = {"--query-gpu=index,uuid,utilization.gpu,memory.used,memory.total":
                   "0, GPU-aaaa, 50, 3000, 48000\n1, GPU-bbbb, 40, 2870, 48000\n",
                   "--query-compute-apps=pid,used_memory,gpu_uuid": "111, 3000, GPU-aaaa\n222, 2870, GPU-bbbb\n"}
        with mock.patch.object(P.shutil, "which", return_value="/usr/bin/nvidia-smi"), \
                mock.patch.object(P, "run_query", side_effect=lambda cmd, *a, **k: answers.get(cmd[1])):
            gpus, apps, err = P.gpu_query("nvidia")
        self.assertIsNone(err)
        self.assertEqual([g["index"] for g in gpus], [0, 1])
        self.assertEqual({a["pid"]: a["gpu_index"] for a in apps}, {111: 0, 222: 1})


if __name__ == "__main__":
    unittest.main()
