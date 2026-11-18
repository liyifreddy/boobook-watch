"""Fixes for the independent review's heavy / medium findings (H1-H4, M2, M5, M6, L2). Each test is that review's
counterexample turned round: it failed before the fix and passes after it."""
import json
import os
import signal
import subprocess
import sys
import time

from helpers import ROOT, chain_dir, make_cfg, run_watchdog, start_watchdog, status, wait_for, write_plan
from test_intake import Base, Card

from boobook_watch import intake as IN


class H1PlanIsOnlyTheProtocol(Base):
    def test_plan_level_hook_and_step_fallback_refused(self):
        card = Card(self.tmp)
        plan = IN.make_plan(card.cfg, "testbox", IN.new_run_id("testbox"))
        marker = os.path.join(self.tmp, "ARBITRARY_HOOK_RAN")
        plan["on_chain_end"] = "touch %s" % marker
        plan["steps"][0]["fallback"] = {"cmd": "touch %s.fb" % marker}
        self.assertIn("on_chain_end", IN.check_intake_plan(plan, card.cfg))
        self.assertIsNotNone(IN.start_check(plan, card.cfg, card.home))
        run_watchdog(card.cfg_path, write_plan(self.tmp, plan), timeout=90)
        self.assertFalse(os.path.exists(marker))
        self.assertFalse(os.path.exists(marker + ".fb"))

    def test_step_cwd_and_switches_refused(self):
        card = Card(self.tmp)
        for change in (lambda p: p["steps"][0].__setitem__("cwd", "/tmp"),
                       lambda p: p.__setitem__("crash_retries", 9),
                       lambda p: p.__setitem__("idle_min", 1)):
            plan = IN.make_plan(card.cfg, "testbox", IN.new_run_id("testbox"))
            change(plan)
            self.assertIsNotNone(IN.check_intake_plan(plan, card.cfg))

    def test_host_free_and_plain_plan_accepted(self):
        card = Card(self.tmp)
        plan = IN.make_plan(card.cfg, "other_host", IN.new_run_id("testbox"))
        self.assertIsNone(IN.check_intake_plan(plan, card.cfg))


class H2ReadoutBoundToRun(Base):
    def test_old_readout_copied_into_new_run_fails(self):
        card = Card(self.tmp)
        plan, rc, out = card.run_intake()
        self.assertEqual(card.cred()["state"], "pass", out)
        stash = os.path.join(self.tmp, "old_readout.json")
        with open(os.path.join(card.cred()["run_dir"], "readout.json")) as f, open(stash, "w") as g:
            g.write(f.read())
        cfg, cfg_path = make_cfg(self.tmp, intake=dict(card.cfg["intake"], collect_cmd="true",
                                                       readout_cmd="cp %s {out}/readout.json" % stash))
        plan2 = IN.make_plan(cfg, "testbox", IN.new_run_id("testbox"))
        run_watchdog(cfg_path, write_plan(self.tmp, plan2), timeout=90)
        cred = IN.read_credential(cfg["watch_home"])
        self.assertEqual(cred["run_id"], plan2["run_id"])
        self.assertEqual(cred["state"], "fail")
        self.assertIn("run_id", cred["why"])

    def test_recordings_outside_run_dir_fail(self):
        card = Card(self.tmp)
        rd = os.path.join(self.tmp, "run1")
        os.makedirs(rd)
        other = os.path.join(self.tmp, "elsewhere.bin")
        open(other, "w").write("x")
        eps = [{"seed": s, "strict": True, "rec_ok": True, "rec_path": other} for s in card.cfg["intake"]["seeds"]]
        p = os.path.join(rd, "readout.json")
        json.dump({"run_id": "r1", "tools_version": "t", "rounds": [{"round": r, "episodes": eps} for r in (1, 2, 3)]},
                  open(p, "w"))
        self.assertEqual(IN.judge_readout(p, card.cfg, run_id="r1", run_dir=rd)[0], "fail")
        for i, e in enumerate(eps):               # relative paths resolve inside the run dir
            e["rec_path"] = "rec_%d.bin" % i
            open(os.path.join(rd, e["rec_path"]), "w").write("x")
        json.dump({"run_id": "r1", "tools_version": "t", "rounds": [{"round": r, "episodes": eps} for r in (1, 2, 3)]},
                  open(p, "w"))
        self.assertEqual(IN.judge_readout(p, card.cfg, run_id="r1", run_dir=rd)[0], "pass")


class H3LiveStepsCount(Base):
    def test_refused_restart_with_live_step_blocks_intake(self):
        card = Card(self.tmp)
        card.run_intake()
        self.assertEqual(card.cred()["state"], "pass")
        flag = os.path.join(self.tmp, "long.done")
        plan, path = card.ordinary("c_long", steps=[{"name": "s1", "cmd": "sleep 30 && touch %s" % flag, "done": flag}])
        p = start_watchdog(card.cfg_path, path)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(chain_dir(card.cfg, "c_long"), "pids", "s1.pid")), 20))
        p.send_signal(signal.SIGKILL)
        p.wait()
        self.assertEqual(IN.running_chains(card.home), ["c_long"])        # watchdog dead, step alive: counted
        with open(os.path.join(card.code, "pkg", "expert.py"), "a") as f:
            f.write("# new\n")
        p2 = start_watchdog(card.cfg_path, path)
        try:
            self.assertTrue(wait_for(lambda: (status(card.cfg, "c_long").get("intake") or {}).get("state") == "refused", 20))
            self.assertEqual(IN.running_chains(card.home), ["c_long"])    # refused but adopting: counted
            iplan = IN.make_plan(card.cfg, "testbox", IN.new_run_id("testbox"))
            self.assertIn("c_long", IN.start_check(iplan, card.cfg, card.home) or "")
        finally:
            p2.send_signal(signal.SIGTERM)
            p2.wait(timeout=30)


class H4SlowFingerprint(Base):
    def test_start_waits_for_admission_and_says_started(self):
        card = Card(self.tmp)
        slow = os.path.join(self.tmp, "slowpy")
        with open(slow, "w") as f:
            f.write('#!/bin/bash\nsleep 3\nexec %s "$@"\n' % card.fakepy)
        os.chmod(slow, 0o755)
        cfg, cfg_path = make_cfg(self.tmp, intake=dict(card.cfg["intake"], python=slow))
        ip = IN.make_plan(cfg, "testbox", IN.new_run_id("testbox"))
        rc, out = run_watchdog(cfg_path, write_plan(self.tmp, ip), timeout=180)
        self.assertEqual(IN.read_credential(cfg["watch_home"])["state"], "pass", out)
        flag = os.path.join(self.tmp, "c4.done")
        plan = {"chain": "c4", "owner": "alice", "gpus": [0], "steps": [{"name": "s1", "cmd": "touch %s" % flag, "done": flag}]}
        path = write_plan(self.tmp, plan)
        env = dict(os.environ, PYTHONPATH=ROOT, BOOBOOK_START_WAIT="4")
        t0 = time.time()
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", cfg_path, "start", path],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(cfg["watch_home"], "c4", "ALL_DONE")), 60))
        # one fingerprint for the whole start (the watchdog's, under the card lock): 2 slow interpreter calls of ~3 s
        self.assertLess(time.time() - t0, 3 * 6 + 10)

    def test_start_reports_refusal_as_failure(self):
        card = Card(self.tmp)
        card.run_intake()
        with open(os.path.join(card.code, "pkg", "expert.py"), "a") as f:
            f.write("# changed\n")
        plan, path = card.ordinary("c5")
        env = dict(os.environ, PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", card.cfg_path, "start", path],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_cheap_start_check_takes_no_fingerprint(self):
        card = Card(self.tmp)
        card.run_intake()
        plan, _ = card.ordinary("c6")
        calls = []
        self.assertIsNone(IN.start_check(plan, card.cfg, card.home, runner=lambda *a, **k: calls.append(a)))
        self.assertEqual(calls, [])


class M5RerunRefusedNotVoided(Base):
    def test_rerun_same_plan_keeps_pass(self):
        card = Card(self.tmp)
        plan, path = card.intake_plan()
        run_watchdog(card.cfg_path, path, timeout=90)
        self.assertEqual(card.cred()["state"], "pass")
        self.assertIn("already ended", IN.start_check(plan, card.cfg, card.home) or "")
        rc, out = run_watchdog(card.cfg_path, path, timeout=90)
        self.assertNotEqual(rc, 0)
        self.assertEqual(card.cred()["state"], "pass")


class M6EnvShInFingerprint(Base):
    def test_env_sh_change_changes_digest(self):
        card = Card(self.tmp, intake={"fingerprint_paths": [{"root": os.path.join(self.tmp, "code"), "mode": "content"}]})
        a = IN.fingerprint(card.cfg)["digest"]
        with open(card.env_sh, "w") as f:
            f.write("export D=/other\nexport CUDA_VISIBLE_DEVICES=1\n")
        b = IN.fingerprint(card.cfg)["digest"]
        self.assertNotEqual(a, IN.UNKNOWN)
        self.assertNotEqual(a, b)


class L2ExcludesAnchored(Base):
    def test_source_dirs_named_like_outputs_count(self):
        root = os.path.join(self.tmp, "code")
        for d in ("outlier", "build", "pkg/out", "pkg/bt"):
            os.makedirs(os.path.join(root, d))
            with open(os.path.join(root, d, "policy.py"), "w") as f:
                f.write("A = 1\n")
        d0, _ = IN.scan({"root": root, "mode": "content"})
        for d in ("outlier", "build", "pkg/out", "pkg/bt"):
            with open(os.path.join(root, d, "policy.py"), "w") as f:
                f.write("A = 2\n")
            d1, _ = IN.scan({"root": root, "mode": "content"})
            self.assertNotEqual(d0, d1, d)
            d0 = d1

    def test_top_level_outputs_still_excluded(self):
        root = os.path.join(self.tmp, "code")
        os.makedirs(os.path.join(root, "out"))
        d0, _ = IN.scan({"root": root, "mode": "content"})
        with open(os.path.join(root, "out", "x.json"), "w") as f:
            f.write("{}")
        self.assertEqual(IN.scan({"root": root, "mode": "content"})[0], d0)


class M2EarlyCopyFailureRegistered(Base):
    def test_copy_failure_writes_refused_row(self):
        from boobook_watch import up as U
        card = Card(self.tmp)
        exp = os.path.join(self.tmp, "expect.tsv")
        cfg_path = make_cfg(self.tmp, intake=card.cfg["intake"], display_tz="Europe/Madrid", patrol={"expect_file": exp})[1]
        plan, path = card.ordinary()

        def runner(cmd, **kw):
            if cmd[0] == "scp":
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        import io
        from contextlib import redirect_stderr
        err = io.StringIO()
        with redirect_stderr(err):
            rc = U.main(["--config", cfg_path, "box", path], runner=runner)
        self.assertEqual(rc, 2)
        self.assertIn("c1", open(exp).read())
        self.assertNotIn("row stays", err.getvalue())
