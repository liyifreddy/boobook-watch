"""Four problems seen in production: deploy without the intake protocol files, intake plan written outside
the deploy directory, ended chains left in the expect file, slow code upload (one packed ssh, skip by hash)."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr

from helpers import make_cfg, packed, write_plan  # noqa: F401

from boobook_watch import config as C
from boobook_watch import doctor as DOC
from boobook_watch import expect as EX
from boobook_watch import intake as IN
from boobook_watch import patrol as PT
from boobook_watch import up as U


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_k119_")
        self.card = os.path.join(self.tmp, "card_home")      # a fake machine: its $HOME
        os.makedirs(self.card)
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, files=True, **over):
        proto = os.path.join(self.tmp, "proto")
        os.makedirs(proto, exist_ok=True)
        for n in ("collect.sh", "readout.sh"):
            p = os.path.join(proto, n)
            if not os.path.exists(p):
                with open(p, "w") as f:
                    f.write("echo %s\n" % n)
        up = {"code_dir": "~/bb/code", "ssh_timeout_s": 7}
        if files:
            up["files"] = [{"from": "proto", "to": "~/bb/proto"}]
        base = {"patrol": {"expect_file": os.path.join(self.tmp, "expect.tsv"), "ssh": ["fake-ssh"]}, "up": up}
        C._merge(base, over)
        return make_cfg(self.tmp, **base)

    def runner(self, argv, **kw):
        """fake ssh: run the remote command in bash with HOME = the fake machine; the watchdog start is faked."""
        self.calls.append((list(argv), kw))
        assert argv[0] == "fake-ssh", argv
        cmd = argv[-1]
        if "boobook_watch.watchdog" in cmd or "boobook_watch.intake" in cmd:
            return subprocess.CompletedProcess(argv, 0, "ok\n", "")
        r = subprocess.run(["bash", "-c", cmd], input=kw.get("input"), capture_output=True,
                           env=dict(os.environ, HOME=self.card), timeout=30)
        out = r.stdout.decode()
        if kw.get("check") and r.returncode:
            raise subprocess.CalledProcessError(r.returncode, argv, out, r.stderr)
        return subprocess.CompletedProcess(argv, r.returncode, out, r.stderr.decode())

    def plan(self, chain="c1"):
        return write_plan(self.tmp, {"chain": chain, "owner": "me", "gpus": [], "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(self.tmp, "d"), "gpu_check": False}]})

    def up(self, path, plan):
        self.calls = []
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = U.main(["--config", path, "box", plan], runner=self.runner)
        return rc, out.getvalue()


class Deploy(Base):
    def test_package_and_proto_reach_the_machine_in_one_packed_ssh(self):
        _, path = self.cfg()
        rc, out = self.up(path, self.plan())
        self.assertEqual(rc, 0)
        for p in ("bb/code/boobook_watch/__init__.py", "bb/code/boobook_watch/deploy.py", "bb/proto/collect.sh",
                  "bb/proto/readout.sh", "bb/code/plans/c1.json", "bb/code/plans/c1.config.json",
                  "bb/code/.boobook_pack.sha"):
            self.assertTrue(os.path.exists(os.path.join(self.card, p)), p)
        self.assertFalse(any(a[0] == "scp" for a, _ in self.calls))
        sends = [kw for _, kw in self.calls if kw.get("input")]
        self.assertEqual(len(sends), 1, "one packed stream")
        self.assertFalse(any("__pycache__" in k for k in packed(sends[0])))
        self.assertIn("KB", out)

    def test_unchanged_code_is_skipped(self):
        _, path = self.cfg()
        self.up(path, self.plan())
        rc, out = self.up(path, self.plan("c2"))
        self.assertEqual(rc, 0)
        sent = packed([kw for _, kw in self.calls if kw.get("input")][0])
        self.assertEqual(sorted(sent), ["H/bb/code/plans/c2.config.json", "H/bb/code/plans/c2.json"])

    def test_missing_proto_on_machine_is_sent_again(self):
        _, path = self.cfg()
        self.up(path, self.plan())
        shutil.rmtree(os.path.join(self.card, "bb/proto"))
        rc, out = self.up(path, self.plan("c2"))
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(self.card, "bb/proto/collect.sh")))
        self.assertIn("bb/proto", out)

    def test_file_deleted_inside_deployed_dir_is_sent_again(self):
        cfg, path = self.cfg()
        self.up(path, self.plan())
        os.remove(os.path.join(self.card, "bb/proto/collect.sh"))
        lines, bad = DOC.host_report(cfg, ["box"], runner=self.runner)
        self.assertTrue(bad)
        self.assertTrue(any("bb/proto/collect.sh" in x for x in lines), lines)
        rc, out = self.up(path, self.plan("c2"))
        self.assertEqual(rc, 0)
        self.assertIn("bb/proto/collect.sh", out)
        self.assertTrue(os.path.exists(os.path.join(self.card, "bb/proto/collect.sh")))
        lines, bad = DOC.host_report(cfg, ["box"], runner=self.runner)
        self.assertFalse(bad, lines)

    def test_changed_local_file_is_sent(self):
        _, path = self.cfg()
        self.up(path, self.plan())
        with open(os.path.join(self.tmp, "proto", "collect.sh"), "w") as f:
            f.write("echo v2\n")
        self.up(path, self.plan("c2"))
        with open(os.path.join(self.card, "bb/proto/collect.sh")) as f:
            self.assertEqual(f.read(), "echo v2\n")

    def test_files_off_sends_no_extra(self):
        _, path = self.cfg(files=False)
        rc, _ = self.up(path, self.plan())
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.card, "bb/proto")))
        self.assertTrue(os.path.exists(os.path.join(self.card, "bb/code/boobook_watch/up.py")))

    def test_missing_local_source_sends_nothing(self):
        _, path = self.cfg(up={"files": [{"from": "nope", "to": "~/x"}]})
        rc, _ = self.up(path, self.plan())
        self.assertEqual(rc, 2)
        self.assertFalse(any(kw.get("input") for _, kw in self.calls))

    def test_doctor_host(self):
        cfg, path = self.cfg()
        lines, bad = DOC.host_report(cfg, ["box"], runner=self.runner)
        self.assertTrue(bad)
        self.assertTrue(any("bb/proto" in x for x in lines), lines)
        self.up(path, self.plan())
        lines, bad = DOC.host_report(cfg, ["box"], runner=self.runner)
        self.assertFalse(bad, lines)
        with open(os.path.join(self.tmp, "proto", "readout.sh"), "a") as f:
            f.write("# changed\n")
        lines, bad = DOC.host_report(cfg, ["box"], runner=self.runner)
        self.assertTrue(bad)


class IntakePlanPlace(Base):
    def test_plan_goes_to_deploy_plans_whatever_the_cwd(self):
        _, path = self.cfg(intake={"enabled": True, "seeds": [1], "rounds": 1, "pass_min": 1,
                                   "collect_cmd": "true {out}", "readout_cmd": "true {out}"})
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        old = os.getcwd()
        os.chdir(elsewhere)
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(IN.main(["--config", path, "plan", "box"]), 0)
                IN.main(["--config", path, "plan", "box", "--out", "plans/named.json"])
        finally:
            os.chdir(old)
        written = out.getvalue().split()
        self.assertTrue(written[0].startswith(os.path.join(self.tmp, "plans") + os.sep), written)
        self.assertEqual(written[1], os.path.join(self.tmp, "plans", "named.json"))
        self.assertEqual(os.listdir(elsewhere), [])


class ExpectEnded(Base):
    def data(self, flags, state="done"):
        now = int(time.time())
        return {"now": now, "gpu": [{"index": 0, "util": 0, "mem_mb": 0, "mem_total_mb": 48000}], "disk": {},
                "chains": [{"dir": "/w/k", "flags": flags, "events": [], "watchdog_alive": False,
                            "status": {"chain": "k", "state": state, "heartbeat_epoch": now}}]}

    def row(self, note=""):
        return [{"host": "h", "chain": "k", "home": "/w", "plan_end": C.iso(time.time() + 7200, {"display_tz": "UTC"}),
                 "owner": "me", "note": note}]

    def test_failed_chain_is_not_should_be_running(self):
        cfg, _ = self.cfg()
        r = PT.judge_host("h", self.data(["CHAIN_FAIL"], "done_with_failures"), None, self.row(), cfg)
        self.assertEqual(r["stop"], [])

    def test_marked_row_gone_from_machine_not_reported(self):
        cfg, _ = self.cfg()
        d = self.data([])
        d["chains"] = []
        for m in ("[done] x", "[failed] x", "[refused] x"):
            self.assertFalse(PT.judge_host("h", d, None, self.row(m), cfg)["stop"], m)
        self.assertTrue(PT.judge_host("h", d, None, self.row("boobook up"), cfg)["stop"])

    def write_expect(self, cfg):
        with open(cfg["patrol"]["expect_file"], "w") as f:
            f.write("host\tchain\thome\tplan_end\towner\tnote\n# a comment\n"
                    "h\tk\t/w\t\tme\tboobook up 10:00\n"
                    "h\tok\t/w\t\tme\tboobook up 10:00\n"
                    "h\tbad\t/w\t\tme\t[refused] no owner\n")

    def test_mark_ended_switch(self):
        cfg, _ = self.cfg()
        self.assertFalse(cfg["patrol"]["mark_ended"])
        self.write_expect(cfg)
        got = EX.mark_ended(cfg, [("h", self.data(["CHAIN_FAIL"]), None, None, [])])
        self.assertEqual(got, [("h", "k", "[failed]")])
        txt = open(cfg["patrol"]["expect_file"]).read()
        self.assertIn("h\tk\t/w\t\tme\t[failed] ", txt)
        self.assertIn("| boobook up 10:00", txt)
        self.assertIn("h\tok\t/w\t\tme\tboobook up 10:00\n", txt)

    def run_prune(self, path, *args, ask=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = EX.main(["--config", path, "prune", *args], ask=ask)
        return rc, out.getvalue()

    def test_prune(self):
        cfg, path = self.cfg()
        self.write_expect(cfg)
        os.makedirs(cfg["patrol"]["out_dir"], exist_ok=True)
        with open(os.path.join(cfg["patrol"]["out_dir"], "last.json"), "w") as f:
            json.dump({"raw": {"h": self.data(["ALL_DONE"])}}, f)
        before = open(cfg["patrol"]["expect_file"]).read()
        rc, out = self.run_prune(path, "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("bad", out)
        self.assertIn("[done]", out)
        self.assertEqual(open(cfg["patrol"]["expect_file"]).read(), before)
        rc, _ = self.run_prune(path, ask=lambda q: "n")
        self.assertEqual(rc, 1)
        self.assertEqual(open(cfg["patrol"]["expect_file"]).read(), before)
        rc, out = self.run_prune(path, "--yes")
        self.assertEqual(rc, 0)
        after = open(cfg["patrol"]["expect_file"]).read()
        self.assertEqual(after, "host\tchain\thome\tplan_end\towner\tnote\n# a comment\n"
                                "h\tok\t/w\t\tme\tboobook up 10:00\n")
        baks = [x for x in os.listdir(self.tmp) if x.startswith("expect.tsv.bak-")]
        self.assertEqual(len(baks), 1)
        self.assertEqual(open(os.path.join(self.tmp, baks[0])).read(), before)


if __name__ == "__main__":
    unittest.main()


class IntakePlanUnconfigured(Base):
    def test_clean_message_and_nonzero_exit(self):
        _, path = self.cfg()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = IN.main(["--config", path, "plan", "box"])
        self.assertNotEqual(rc, 0)
        msg = err.getvalue()
        self.assertNotIn("Traceback", msg)
        self.assertIn("intake.collect_cmd", msg)
        self.assertIn(path, msg)
        self.assertEqual(len(msg.strip().splitlines()), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "plans")))
