"""Five small fixes after a remote trial (free-card table wording, machine name in events,
box stop vs expect, intake show --json, ssh hang in boobook up)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr

from helpers import make_cfg, write_plan  # noqa: F401

from boobook_watch import board as B
from boobook_watch import config as C
from boobook_watch import intake as IN
from boobook_watch import patrol as PT
from boobook_watch import up as U
from boobook_watch import watchdog as W
from boobook_watch.i18n import t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, **over):
        base = {"patrol": {"expect_file": os.path.join(self.tmp, "expect.tsv"), "ssh": ["fake-ssh"]},
                "up": {"code_dir": "~/bb", "ssh_timeout_s": 7}}
        base.update(over)
        return make_cfg(self.tmp, **base)


class FreeCardTable(Base):
    def data(self, visible):
        return {"gpu": [{"index": 0, "util": 90, "mem_mb": 3000, "mem_total_mb": 48000}],
                "gpu_apps": [{"pid": 77, "gpu_index": 0, "mem_mb": 2400, "visible": visible, "ours": False}]}

    def test_unseen_pid_on_our_card_is_ours_not_foreign(self):
        cfg, _ = self.cfg(lang="zh")
        row = PT.card_rows(self.data(False), [("run1", "me", [0])], cfg)[0]
        self.assertEqual(row["foreign_mb"], 0)
        self.assertEqual(row["unknown_mb"], 0)
        line = B.gpu_table([dict(row, host="gpu-a")], lambda k, **v: t(cfg, k, **v))[4]
        self.assertNotIn("不是我们的", line)
        self.assertIn("run1", line)

    def test_unseen_pid_without_our_chain_says_unidentified(self):
        cfg, _ = self.cfg(lang="zh")
        row = PT.card_rows(self.data(False), [], cfg)[0]
        self.assertEqual(row["foreign_mb"], 0)
        self.assertEqual(row["unknown_mb"], 2400)
        self.assertFalse(row["free"])
        line = B.gpu_table([dict(row, host="gpu-a")], lambda k, **v: t(cfg, k, **v))[4]
        self.assertIn("认不出 2.3G", line)
        self.assertNotIn("不是我们的", line)

    def test_visible_foreign_unchanged(self):
        cfg, _ = self.cfg(lang="zh")
        row = PT.card_rows(self.data(True), [], cfg)[0]
        self.assertEqual(row["foreign_mb"], 2400)
        line = B.gpu_table([dict(row, host="gpu-a")], lambda k, **v: t(cfg, k, **v))[4]
        self.assertIn("不是我们的 2.3G", line)


class MachineName(Base):
    def test_remote_config_carries_the_alias(self):
        cfg, path = self.cfg()
        pp = write_plan(self.tmp, {"chain": "c1", "owner": "me", "gpus": [], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d"), "gpu_check": False}]})
        sent = {}

        def runner(argv, **kw):
            if argv[0] == "scp" and argv[-2].endswith(".config.json"):
                with open(argv[-2]) as f:
                    sent.update(json.load(f))

            class R:
                returncode, stdout, stderr = 0, "", ""
            return R()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(U.main(["--config", path, "gpu-a", pp], runner=runner), 0)
        self.assertEqual(sent.get("host"), "gpu-a")

    def test_events_have_alias_and_hostname(self):
        cfg, _ = self.cfg(host="gpu-a")
        pp = write_plan(self.tmp, {"chain": "c2", "owner": "me", "gpus": [], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d"), "gpu_check": False}]})
        w = W.Watchdog(pp, cfg)
        w.info("x", "hello")
        with open(w.events_path, encoding="utf-8") as f:
            j = json.loads(f.read().strip().split("\t")[-1])
        self.assertEqual(j["box"], "gpu-a")
        self.assertTrue(j["hostname"])


class StopByHand(Base):
    def chain_data(self, flags):
        now = int(time.time())
        return {"now": now, "gpu": [{"index": 0, "util": 0, "mem_mb": 0, "mem_total_mb": 48000}], "disk": {},
                "chains": [{"dir": "/w/k", "flags": flags, "events": [], "watchdog_alive": False,
                            "status": {"chain": "k", "state": "stopped", "heartbeat_epoch": now}}]}

    def expect(self, note=""):
        return [{"host": "h", "chain": "k", "home": "/w", "plan_end": C.iso(time.time() + 7200, {"display_tz": "UTC"}), "owner": "me", "note": note}]

    def test_stopped_flag_is_not_should_be_running(self):
        cfg, _ = self.cfg()
        r = PT.judge_host("h", self.chain_data(["STOPPED"]), None, self.expect(), cfg)
        self.assertEqual(r["stop"], [])

    def test_stopped_note_is_not_should_be_running(self):
        cfg, _ = self.cfg()
        d = self.chain_data([])
        d["chains"] = []
        r = PT.judge_host("h", d, None, self.expect("[stopped] by hand"), cfg)
        self.assertFalse(r["stop"])

    def test_stopped_chain_without_flag_still_reported_when_idle(self):
        cfg, _ = self.cfg()
        r = PT.judge_host("h", self.chain_data([]), None, self.expect(), cfg)
        self.assertTrue(r["stop"])

    def test_without_stop_still_reported(self):
        cfg, _ = self.cfg()
        d = self.chain_data([])
        d["chains"] = []
        r = PT.judge_host("h", d, None, self.expect(""), cfg)
        self.assertTrue(r["stop"])

    def test_box_stop_marks_expect_row(self):
        cfg, path = self.cfg()
        U.add_expect(cfg, "local", "k", cfg["watch_home"], "", "me", "boobook up 10:00")
        os.makedirs(os.path.join(cfg["watch_home"], "k"))
        with redirect_stdout(io.StringIO()):
            W.main(["--config", path, "stop", "--chain", "k", "--by", "sam"])
        row = PT.read_expect(cfg["patrol"]["expect_file"], cfg)[0]
        self.assertTrue(row["note"].startswith(U.STOPPED))

    def test_box_stop_without_expect_file_writes_none(self):
        cfg, path = self.cfg()
        os.makedirs(os.path.join(cfg["watch_home"], "k"))
        with redirect_stdout(io.StringIO()):
            W.main(["--config", path, "stop", "--chain", "k"])
        self.assertFalse(os.path.exists(cfg["patrol"]["expect_file"]))


class IntakeShowJson(Base):
    def run_show(self, extra):
        cfg, path = self.cfg()
        home = os.path.expanduser(cfg["watch_home"])
        IN.write_credential(home, {"state": "pass", "run_id": "r1", "host": "gpu-a", "run_dir": self.tmp})
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = IN.main(["--config", path, "show"] + extra)
        return rc, out.getvalue(), err.getvalue()

    def test_stdout_is_pure_json(self):
        rc, out, err = self.run_show([])
        self.assertEqual(json.loads(out)["state"], "pass")
        self.assertTrue(err.strip())

    def test_json_flag_only_json(self):
        rc, out, err = self.run_show(["--json"])
        self.assertEqual(json.loads(out)["state"], "pass")
        self.assertEqual(err.strip(), "")


class SshHang(Base):
    def plan(self):
        return write_plan(self.tmp, {"chain": "c9", "owner": "me", "gpus": [], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d"), "gpu_check": False}]})

    def test_timeout_passed_and_hint_printed(self):
        cfg, path = self.cfg(lang="zh")
        seen = []

        def runner(argv, **kw):
            seen.append(kw.get("timeout"))
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = U.main(["--config", path, "gpu-a", self.plan()], runner=runner)
        self.assertEqual(rc, 2)
        self.assertEqual(seen, [7])
        self.assertIn("ssh 会话满了", err.getvalue())

    def test_session_refused_hint_on_start(self):
        cfg, path = self.cfg()

        def runner(argv, **kw):
            assert kw.get("timeout") == 7

            class R:
                returncode, stdout = 0, ""
                stderr = ""
            if "start" in argv[-1]:
                R.returncode, R.stderr = 255, "channel 2: open failed: Session open refused by peer"
            return R()
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = U.main(["--config", path, "gpu-a", self.plan()], runner=runner)
        self.assertEqual(rc, 2)
        self.assertIn("ControlMaster", err.getvalue())


if __name__ == "__main__":
    unittest.main()
