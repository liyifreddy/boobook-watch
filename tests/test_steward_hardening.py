"""Steward hardening (second independent review): action values cannot inject options or leave watch_home /
the deploy directory, a per-round cap, and the board given to the agent carries no command lines."""
import json
import os
import shutil
import subprocess
import time
import unittest

from helpers import make_cfg, tmpdir
from boobook_watch import patrol as PT
from boobook_watch import steward as S


class R:
    returncode, stdout, stderr = 0, "", ""


class Values(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.calls = []
        self.cfg, _ = make_cfg(self.tmp, steward={"actions": {"stop": "boobook box stop --chain -- {chain}",
                                                               "tail": "tail -n 5 -- {path}"},
                                                   "action_max_per_hour": 1, "action_timeout_s": 5})
        self.sd = os.path.join(self.tmp, "sd")
        os.makedirs(self.sd)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, cmd, **kw):
        self.calls.append(cmd)
        return R()

    def go(self, text):
        out, done = [], 0
        for name, args, raw, err in S.parse_actions(text):
            rec = S.run_action(self.cfg, self.sd, name, args, err, 1e9, self.runner, ran_this_round=done)
            done += rec["ran"]
            out.append(rec.get("refused"))
        return out

    def test_option_refused(self):
        self.assertEqual(self.go("ACTION: stop chain=--all"), ["bad_option"])
        self.assertEqual(self.calls, [])

    def test_traversal_refused(self):
        self.assertEqual(self.go("ACTION: tail path=../../../etc/shadow"), ["bad_path"])
        self.assertEqual(self.go("ACTION: tail path=logs/../../x"), ["bad_path"])
        self.assertEqual(self.calls, [])

    def test_absolute_outside_refused_inside_ok(self):
        self.assertEqual(self.go("ACTION: tail path=/home/u/notes.txt"), ["bad_path"])
        inside = os.path.join(os.path.realpath(os.path.expanduser(self.cfg["watch_home"])), "c1", "events.log")
        self.assertEqual(self.go("ACTION: tail path=%s" % inside), [None])
        self.assertEqual(len(self.calls), 1)

    def test_deploy_dir_allowed(self):
        self.cfg["_path"] = os.path.join(self.tmp, "deploy", "boobook.json")
        os.makedirs(os.path.join(self.tmp, "deploy"))
        p = os.path.join(os.path.realpath(self.tmp), "deploy", "patrol_out", "board.md")
        self.assertEqual(self.go("ACTION: tail path=%s" % p), [None])

    def test_round_cap_counts_different_targets(self):
        r = self.go("\n".join("ACTION: stop chain=c%d" % i for i in range(5)))
        self.assertEqual(r, [None, None, "round_limit", "round_limit", "round_limit"])
        self.assertEqual(len(self.calls), 2)

    def test_plain_values_still_run(self):
        self.assertEqual(self.go("ACTION: stop chain=c-1.a"), [None])


def probe_data(now):
    return {"now": now, "host": "h", "gpu": [{"index": 0, "util": 50, "mem_mb": 3000, "mem_total_mb": 48000}],
            "gpu_apps": [{"pid": 4242, "gpu_index": 0, "mem_mb": 2500, "user": "bob", "ours_by_user": True,
                          "visible": True, "cmd": "python train.py --token SECRET-OTHER-ARG"}],
            "disk": {}, "chains": [], "loadavg": [9.0, 9.0, 9.0], "ncpu": 8,
            "procs": {"top": [{"pid": 77, "user": "carol", "cpu_pct": 300, "ours": False,
                               "cmd": "claude -n SECRET-SESSION-NAME"}], "cpu_pct_others": 300}}


class Board(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        hosts = os.path.join(self.tmp, "hosts.tsv")
        with open(hosts, "w") as f:
            f.write("h\tyes\t\n")
        self.over = dict(patrol={"hosts_file": hosts, "expect_file": os.path.join(self.tmp, "expect.tsv"),
                                 "out_dir": os.path.join(self.tmp, "po")})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, json.dumps(probe_data(int(time.time()))).encode(), b"")

    def read(self, cfg, name):
        p = os.path.join(cfg["patrol"]["out_dir"], name)
        return open(p, encoding="utf-8").read() if os.path.exists(p) else None

    def test_off_no_steward_view_board_unchanged(self):
        cfg, _ = make_cfg(self.tmp, **self.over)
        PT.run_round(cfg, runner=self.runner)
        self.assertIsNone(self.read(cfg, S.STEWARD_BOARD))
        self.assertIsNone(self.read(cfg, S.STEWARD_LAST))
        self.assertIn("SECRET-SESSION-NAME", self.read(cfg, "board.md"))     # the human board is untouched

    def test_on_steward_view_has_no_command_lines(self):
        cfg, _ = make_cfg(self.tmp, steward={"enabled": True, "detach": False, "cmd": "cat {prompt_file}"}, **self.over)
        PT.run_round(cfg, runner=self.runner)
        b, j = self.read(cfg, S.STEWARD_BOARD), self.read(cfg, S.STEWARD_LAST)
        for text in (b, j):
            self.assertNotIn("SECRET", text)
        self.assertIn("carol", b)                  # who and how much stays
        self.assertIn("SECRET-SESSION-NAME", self.read(cfg, "board.md"))
        sd = S.out_dir(cfg, cfg["patrol"]["out_dir"])
        rounds = os.listdir(os.path.join(sd, "rounds"))
        prompt = open(os.path.join(sd, "rounds", rounds[0], "prompt.txt"), encoding="utf-8").read()
        self.assertNotIn("SECRET", prompt)
        self.assertIn(S.STEWARD_LAST, prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
