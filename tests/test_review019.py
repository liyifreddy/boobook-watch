"""Three blockers from the second independent review:
1 the cron line printed by `boobook-relay cron` must actually run (taken verbatim, executed offline)
2 restart: group leader gone but its children still running -> adopt / watch them, the done flag does not win
3 restart: plan_end "HH:MM" is not re-read hours later (which moved the deadline to tomorrow)
"""
import io
import json
import os
import shutil
import signal
import subprocess
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

from helpers import ROOT, chain_dir, events, make_cfg, start_watchdog, status, tmpdir, wait_for, write_plan

from boobook_watch import config as C
from boobook_watch import probe as P
from boobook_watch import relay as R
from boobook_watch import watchdog as W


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


# ------------------------------------------------------------------ 1
class CronLine(Base):
    def relay_cfg(self):
        hosts = os.path.join(self.tmp, "hosts.tsv")
        open(hosts, "w").close()                       # no hosts: the round runs offline
        exp = os.path.join(self.tmp, "expect.tsv")
        open(exp, "w").close()
        return make_cfg(self.tmp, patrol={"hosts_file": hosts, "expect_file": exp,
                                          "out_dir": os.path.join(self.tmp, "relay_out")})

    def test_generated_cron_line_runs_verbatim(self):
        if not os.path.exists("/usr/bin/flock") or not os.path.exists("/usr/bin/env"):
            self.skipTest("flock not installed here")
        cfg, path = self.relay_cfg()
        os.makedirs(cfg["patrol"]["out_dir"])
        line = R.cron_line(cfg)
        fields = line.split(None, 5)
        self.assertEqual(fields[:5], ["*/30", "*", "*", "*", "*"])
        r = subprocess.run(["bash", "-c", fields[5]], cwd=self.tmp, capture_output=True, text=True, timeout=60)
        with open(os.path.join(cfg["patrol"]["out_dir"], "cron.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertEqual(r.returncode, 0, log)
        self.assertNotIn("unrecognized arguments", log)
        self.assertTrue(os.path.exists(os.path.join(cfg["patrol"]["out_dir"], "board_latest.md")))

    def test_config_after_the_subcommand_is_accepted(self):
        cfg, path = self.relay_cfg()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(R.main(["cron", "--config", path]), 0)
            self.assertEqual(R.main(["--config", path, "cron"]), 0)


# ------------------------------------------------------------------ 2
class LeaderGone(Base):
    def orphan_group(self, cfg, chain, step):
        """A step whose group leader has already exited while a child keeps running (pid file from the old watchdog)."""
        p = subprocess.Popen(["bash", "-c", "sleep 60 & sleep 1; exit 0"], start_new_session=True)
        self.procs.append(p)
        self.assertTrue(wait_for(lambda: P.proc_start(p.pid) is not None, 5))
        st = P.proc_start(p.pid)
        d = os.path.join(chain_dir(cfg, chain), "pids")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, step + ".pid"), "w") as f:
            f.write("%d %s main 1\n" % (p.pid, st))
        p.wait(timeout=10)                               # leader exited (and reaped); the sleep child lives on
        self.assertFalse(P.pid_alive(p.pid))
        self.assertTrue(P.group_alive(p.pid))
        return p.pid

    def test_done_flag_does_not_win_over_live_children(self):
        cfg, path = make_cfg(self.tmp)
        pgid = self.orphan_group(cfg, "og", "s1")
        open(self.flag("s1"), "w").close()
        pp = write_plan(self.tmp, {"chain": "og", "gpus": [], "steps": [
            {"name": "s1", "cmd": "echo x >> %s/count" % self.out, "done": self.flag("s1")}]})
        w = start_watchdog(path, pp)
        self.procs.append(w)
        kinds = lambda: [e["kind"] for e in events(cfg, "og")] if os.path.exists(  # noqa: E731
            os.path.join(chain_dir(cfg, "og"), "events.log")) else []
        self.assertTrue(wait_for(lambda: "adopt" in kinds(), 10), kinds())
        self.assertNotIn("skip_done", kinds(), "the done flag was trusted while the step's processes still ran")
        time.sleep(0.5)
        self.assertIsNone(w.poll(), "the chain ended while the step's processes were still running")
        self.assertEqual(status(cfg, "og")["state_code"], "running")
        os.killpg(pgid, signal.SIGKILL)                 # the children end
        w.wait(timeout=20)
        self.assertEqual(status(cfg, "og")["results"], {"s1": "ok"})
        self.assertFalse(os.path.exists(os.path.join(self.out, "count")), "nothing new was started")

    def test_members_are_recorded_while_watching(self):
        cfg, path = make_cfg(self.tmp)
        pp = write_plan(self.tmp, {"chain": "mr", "gpus": [], "steps": [
            {"name": "s1", "cmd": "sleep 30 & sleep 30", "done": self.flag("s1")}]})
        w = start_watchdog(path, pp)
        self.procs.append(w)
        mf = os.path.join(chain_dir(cfg, "mr"), "pids", "s1.members")
        self.assertTrue(wait_for(lambda: os.path.exists(mf) and len(open(mf).read().split("\n")) >= 3, 10))
        open(os.path.join(chain_dir(cfg, "mr"), "STOP"), "w").close()
        w.wait(timeout=20)


# ------------------------------------------------------------------ 3
class PlanEndRestart(Base):
    def at(self, hhmm, cfg):
        z = C._zone(cfg)
        d = datetime.now(z).replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0)
        return d.timestamp()

    def test_restart_keeps_the_registered_deadline(self):
        cfg, path = make_cfg(self.tmp, display_tz="Europe/Madrid")
        pp = write_plan(self.tmp, {"chain": "pe", "gpus": [], "plan_end": "08:30",
                                   "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")}]})
        with mock.patch("time.time", return_value=self.at("08:00", cfg)):
            w1 = W.Watchdog(pp, cfg)
            w1.write_status()
        first = w1.plan_end_epoch
        self.assertEqual(C.to_dt(first, cfg).strftime("%H:%M"), "08:30")
        with mock.patch("time.time", return_value=self.at("16:00", cfg)):   # restarted 8 h later, same day
            w2 = W.Watchdog(pp, cfg)
        self.assertEqual(w2.plan_end_epoch, first, "the deadline moved by %s s on restart" % (w2.plan_end_epoch - first))

    def test_a_changed_plan_end_is_read_again(self):
        cfg, path = make_cfg(self.tmp, display_tz="Europe/Madrid")
        plan = {"chain": "pe2", "gpus": [], "plan_end": "08:30", "steps": [{"name": "s1", "cmd": "true", "done": self.flag("s1")}]}
        pp = write_plan(self.tmp, plan)
        with mock.patch("time.time", return_value=self.at("08:00", cfg)):
            w1 = W.Watchdog(pp, cfg)
            w1.write_status()
        plan["plan_end"] = "09:00"
        write_plan(self.tmp, plan)
        with mock.patch("time.time", return_value=self.at("08:10", cfg)):
            w2 = W.Watchdog(pp, cfg)
        self.assertEqual(C.to_dt(w2.plan_end_epoch, cfg).strftime("%H:%M"), "09:00")


if __name__ == "__main__":
    unittest.main()
