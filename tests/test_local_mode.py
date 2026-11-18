"""Local mode: host "local" means this computer — no ssh, no copy; up starts the watchdog here and the patrol
probes here. Plus the auto empty-GPU threshold and $BOOBOOK_DONE."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from helpers import make_cfg, set_gpu, write_plan, wait_for, ROOT  # noqa: F401

from boobook_watch import patrol as PT
from boobook_watch import up as U
from boobook_watch import watchdog as W


class LocalMode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_test_")
        os.environ["BOOBOOK_START_WAIT"] = "20"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, **over):
        hosts = os.path.join(self.tmp, "hosts.tsv")
        with open(hosts, "w") as f:
            f.write("local\tyes\tthis computer\n")
        base = {"up": {"code_dir": os.path.join(self.tmp, "code")},
                "patrol": {"hosts_file": hosts, "expect_file": os.path.join(self.tmp, "expect.tsv"),
                           "ssh": ["false-ssh-must-not-be-used"]}}
        base.update(over)
        return make_cfg(self.tmp, **base)

    def test_probe_cmd_has_no_ssh(self):
        cfg, _ = self.cfg()
        cmd = PT.probe_cmd(cfg, "local", ["/x"], "stdin")
        self.assertEqual(cmd[0], sys.executable)
        self.assertNotIn("false-ssh-must-not-be-used", cmd)
        remote = PT.probe_cmd(cfg, "gpu-a", ["/x"], "stdin")
        self.assertEqual(remote[0], "false-ssh-must-not-be-used")   # other hosts unchanged

    def test_up_local_runs_a_chain_and_patrol_sees_it(self):
        cfg, path = self.cfg()
        out = os.path.join(self.tmp, "out")
        plan = {"chain": "hello", "owner": "me", "gpus": [0], "steps": [
            {"name": "s1", "cmd": "mkdir -p %s && echo \"$BOOBOOK_DONE\" > %s/s1.env && touch \"$BOOBOOK_DONE\"" % (out, out),
             "done": os.path.join(out, "s1.done")},
            {"name": "s2", "cmd": "touch \"$BOOBOOK_DONE\"", "done": os.path.join(out, "s2.done"), "needs_ok": True}]}
        pp = write_plan(self.tmp, plan)
        env = dict(os.environ)
        os.environ["PYTHONPATH"] = ROOT
        try:
            with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
                rc = U.main(["--config", path, "local", pp])
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 0, so.getvalue() + se.getvalue())
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "code", "plans", "hello.json")))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "code", "plans", "hello.config.json")))
        home = os.path.join(cfg["watch_home"], "hello")
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(home, "ALL_DONE")), timeout=30))
        with open(os.path.join(out, "s1.env")) as f:
            self.assertEqual(f.read().strip(), os.path.join(out, "s1.done"))     # $BOOBOOK_DONE
        rows = PT.read_expect(cfg["patrol"]["expect_file"], cfg)
        self.assertEqual(rows[0]["host"], "local")
        self.assertTrue(rows[0]["note"].startswith("boobook up"), rows[0])
        data, err, _ = PT.probe_host(cfg, "local", [cfg["watch_home"]])
        self.assertIsNone(err)
        self.assertIn("hello", json.dumps(data))
        with redirect_stdout(io.StringIO()):
            PT.main(["--config", path])
        with open(os.path.join(cfg["patrol"]["out_dir"], "board.md"), encoding="utf-8") as f:
            board = f.read()
        self.assertIn("local", board)
        self.assertIn("hello", board)

    def test_refused_marker_and_correction_are_machine_read(self):
        cfg, path = self.cfg(lang="zh")
        U.refuse(cfg, "local", "c1", "why")
        row = PT.read_expect(cfg["patrol"]["expect_file"], cfg)[0]
        self.assertTrue(row["note"].startswith(U.REFUSED))
        self.assertTrue(U.is_refused_note(row["note"]))
        self.assertTrue(U.is_refused_note("起链被拒：old v1 row"))
        self.assertFalse(U.is_refused_note("boobook up 11-18 started"))

    def test_default_owner_fills_a_plan_without_owner(self):
        cfg, path = self.cfg(default_owner="sam")
        pp = write_plan(self.tmp, {"chain": "noowner", "gpus": [], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d"), "gpu_check": False}]})
        calls = []

        def runner(argv, **kw):
            calls.append(argv)

            class R:
                returncode, stdout, stderr = 0, "", ""
            return R()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = U.main(["--config", path, "gpu-a", pp], runner=runner)
        self.assertEqual(rc, 0)
        self.assertEqual(PT.read_expect(cfg["patrol"]["expect_file"], cfg)[0]["owner"], "sam")


class AutoEmpty(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wd(self, em):
        cfg, path = make_cfg(self.tmp, watchdog={"tick_s": 0.1, "kill_grace_s": 1, "cpu_sample_s": 0, "empty_mem_mb": em})
        pp = write_plan(self.tmp, {"chain": "a", "owner": "me", "gpus": [0], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d")}]})
        return W.Watchdog(pp, cfg)

    def test_auto_uses_memory_at_start_plus_margin(self):
        set_gpu(self.tmp, mem=1900)              # a desktop holds 1.9 GB
        w = self.wd("auto")
        w.probe()
        self.assertEqual(w.gpu_state({})[0], "empty")
        set_gpu(self.tmp, mem=1900 + 1500)       # someone else started on it
        w.probe()
        self.assertEqual(w.gpu_state({})[0], "busy")

    def test_fixed_number_unchanged(self):
        set_gpu(self.tmp, mem=1900)
        w = self.wd(2000)
        w.probe()
        self.assertEqual(w.gpu_state({})[0], "empty")
        set_gpu(self.tmp, mem=2100)
        w.probe()
        self.assertEqual(w.gpu_state({})[0], "busy")

    def test_bad_value_refused_at_load(self):
        from boobook_watch import config as C
        with self.assertRaises(C.ConfigError):
            make_cfg(self.tmp, watchdog={"empty_mem_mb": "big"})
        self.assertTrue(C.ConfigError)


if __name__ == "__main__":
    unittest.main()
