"""Card intake check (design: deliverable section 14 ①, acceptance rows 1 and 2).
Zero GPUs: fake nvidia readout with uuid / driver, a fake interpreter that prints a pip freeze from a file,
a fake producer that writes 3 rounds x 5 starts and logs every episode it runs, a fake readout."""
import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
import unittest
from contextlib import redirect_stderr

from helpers import ROOT, chain_dir, events, make_cfg, run_watchdog, start_watchdog, status, tmpdir, wait_for, write_plan

from boobook_watch import intake as IN
from boobook_watch import config as C

SEEDS = [11, 12, 13, 14, 15]


def jdump(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)


class Card:
    """One fake card: GPU identity, interpreter, code dir, env.sh, producer, readout; all under tmp."""

    def __init__(self, tmp, **over):
        self.tmp = tmp
        self.code = os.path.join(tmp, "code")
        os.makedirs(os.path.join(self.code, "pkg"))
        with open(os.path.join(self.code, "pkg", "expert.py"), "w") as f:
            f.write("def act():\n    return 1\n")
        with open(os.path.join(self.code, "pkg", "cfg.yaml"), "w") as f:
            f.write("speed: 1\n")
        self.env_sh = os.path.join(tmp, "env.sh")
        with open(self.env_sh, "w") as f:
            f.write("export D=/data\n")
        self.freeze = os.path.join(tmp, "freeze.txt")
        with open(self.freeze, "w") as f:
            f.write("numpy==1.26.4\ntorch==2.3.0\ndemo @ file:///opt/Wheels/BuildA/demo.whl\n")
        self.fakepy = os.path.join(tmp, "fakepy")
        with open(self.fakepy, "w") as f:
            f.write('#!/bin/bash\nif [ "$1" = "-c" ]; then echo /fake/python; echo 3.10.12; exit 0; fi\n'
                    'if [ "$1 $2 $3" = "-m pip freeze" ]; then cat %s; exit $?; fi\nexit 9\n' % self.freeze)
        os.chmod(self.fakepy, 0o755)
        self.calls = os.path.join(tmp, "producer_calls.txt")
        self.ctl = os.path.join(tmp, "ctl.json")
        jdump(self.ctl, {})
        self.prod = os.path.join(tmp, "prod.py")
        with open(self.prod, "w") as f:
            f.write(textwrap.dedent('''
                import json, os, sys, time
                out = sys.argv[1]; rounds = int(sys.argv[-1]); seeds = sys.argv[2:-1]
                ctl = json.load(open(%r)); k = 0; res = []
                for r in range(1, rounds + 1):
                    for s in seeds:
                        t0 = time.time(); time.sleep(ctl.get("ep_s", 0)); k += 1
                        rec = os.path.join(out, "rec_r%%d_s%%s.bin" %% (r, s)); open(rec, "w").write("x")
                        with open(%r, "a") as c: c.write("%%s %%d %%s\\n" %% (out, r, s))
                        res.append({"round": r, "seed": int(s), "strict": k > ctl.get("fail", 0), "rec_path": rec, "rec_ok": True})
                        with open(os.path.join(out, "episodes.jsonl"), "a") as f:
                            f.write(json.dumps({"episode_file": os.path.basename(rec), "round": r, "seed": int(s),
                                                "t_start": t0, "t_end": time.time()}) + "\\n")
                        if ctl.get("touch_src_at") == k:
                            open(%r, "a").write("# changed during intake\\n")
                json.dump(res, open(os.path.join(out, "results.json"), "w"))
            ''' % (self.ctl, self.calls, os.path.join(self.code, "pkg", "expert.py"))))
        self.read = os.path.join(tmp, "readout.py")
        with open(self.read, "w") as f:
            f.write(textwrap.dedent('''
                import json, os, sys
                out = sys.argv[1]; res = json.load(open(os.path.join(out, "results.json"))); rounds = {}
                run_id = sys.argv[2] if len(sys.argv) > 2 else None
                for e in res:
                    rounds.setdefault(e["round"], []).append({k: e[k] for k in ("seed", "strict", "rec_path", "rec_ok")})
                d = {"run_id": run_id, "rounds": [{"round": r, "episodes": v} for r, v in sorted(rounds.items())],
                     "tools_version": "tools-0.3", "report_path": os.path.join(out, "report.md")}
                json.dump(d, open(os.path.join(out, "readout.json"), "w"))
            '''))
        self.gpu = os.path.join(tmp, "fake_gpu.json")
        jdump(self.gpu, {"gpus": [{"index": 0, "util": 0, "mem_mb": 0, "mem_total_mb": 24000, "uuid": "GPU-aaaa",
                                   "driver": "550.54"}], "apps": []})
        intake = {"require_intake": True, "seeds": SEEDS, "rounds": 3, "pass_min": 14, "gpus": [0],
                  "collect_cmd": "%s %s {out} {seeds} {rounds}" % (sys.executable, self.prod),
                  "readout_cmd": "%s %s {out} {run_id}" % (sys.executable, self.read),
                  "episodes": {"file": "{out}/episodes.jsonl", "id": ["episode_file"]},
                  "python": self.fakepy, "env_sh": self.env_sh, "instance_id_cmd": "echo inst-0001",
                  "fingerprint_paths": [{"root": self.code, "mode": "content"}, {"file": self.env_sh}],
                  "host_lock_timeout_s": 20}
        intake.update(over.pop("intake", {}))
        self.cfg, self.cfg_path = make_cfg(tmp, intake=intake, **over)
        self.home = self.cfg["watch_home"]

    def ctl_set(self, **kw):
        jdump(self.ctl, kw)

    def n_calls(self):
        try:
            with open(self.calls) as f:
                return len(f.read().splitlines())
        except OSError:
            return 0

    def intake_plan(self):
        plan = IN.make_plan(self.cfg, "testbox", IN.new_run_id("testbox"))
        return plan, write_plan(self.tmp, plan)

    def run_intake(self):
        plan, path = self.intake_plan()
        rc, out = run_watchdog(self.cfg_path, path, timeout=90)
        return plan, rc, out

    def ordinary(self, name="c1", steps=None, **kw):
        flag = os.path.join(self.tmp, name + ".done")
        plan = {"chain": name, "owner": "alice", "gpus": [0],     # boobook-up refuses a plan without owner
                "steps": steps or [{"name": "s1", "cmd": "touch %s" % flag, "done": flag}], **kw}
        return plan, write_plan(self.tmp, plan)

    def cred(self):
        return IN.read_credential(self.home)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ readout: exactly 3 x 5, >= 14 of 15
def readout(passed=15, rounds=(1, 2, 3), seeds=SEEDS, tools="tools-0.3", drop=0, rec_ok=True, strict_none=False):
    rs, k = [], 0
    for r in rounds:
        eps = []
        for s in seeds:
            k += 1
            eps.append({"seed": s, "strict": None if strict_none else k <= passed, "rec_path": "rec_%d_%d" % (r, s),
                        "rec_ok": rec_ok})
        rs.append({"round": r, "episodes": eps})
    if drop:
        rs[-1]["episodes"] = rs[-1]["episodes"][:-drop]
    d = {"rounds": rs, "report_path": "/x/report.md"}
    if tools:
        d["tools_version"] = tools
    return d


class Readout(Base):
    def judge(self, d, raw=None):
        cfg = make_cfg(self.tmp, intake={"seeds": SEEDS, "rounds": 3, "pass_min": 14})[0]
        p = os.path.join(self.tmp, "readout.json")
        with open(p, "w") as f:
            f.write(raw if raw is not None else json.dumps(d))
        return IN.judge_readout(p, cfg)

    def test_14_of_15_passes_13_does_not(self):
        self.assertEqual(self.judge(readout(14))[0], "pass")
        st, why, s = self.judge(readout(13))
        self.assertEqual((st, s["passed"], s["total"]), ("fail", 13, 15), why)

    def test_wrong_totals_never_pass(self):
        self.assertEqual(self.judge({"rounds": [], "tools_version": "t"})[0], "fail")             # 0/0
        self.assertEqual(self.judge(readout(14, drop=1))[0], "fail")                            # 14/14
        self.assertEqual(self.judge(readout(15, rounds=(1, 2, 2)))[0], "fail")                  # repeated round
        self.assertEqual(self.judge(readout(10, rounds=(1, 2)))[0], "fail")                     # missing round
        self.assertEqual(self.judge(readout(15, seeds=[11, 11, 13, 14, 15]))[0], "fail")        # repeated start
        self.assertEqual(self.judge(readout(15, tools=None))[0], "fail")                        # tools version
        self.assertEqual(self.judge(readout(15, rec_ok=False))[0], "fail")                      # recording
        self.assertEqual(self.judge(readout(15, strict_none=True))[0], "fail")                  # could not judge

    def test_unreadable_readout_is_void(self):
        self.assertEqual(self.judge(None, raw=json.dumps(readout(15))[:60])[0], "void")          # half JSON
        cfg = make_cfg(self.tmp, intake={"seeds": SEEDS})[0]
        self.assertEqual(IN.judge_readout(os.path.join(self.tmp, "none.json"), cfg)[0], "void")


# ------------------------------------------------------------------ fingerprint (D1 / D2)
class Fingerprint(Base):
    def test_freeze_order_does_not_matter_path_case_does(self):
        a = "torch==2.3.0\nNumPy==1.26.4\n\n demo @ file:///opt/Wheels/BuildA/demo.whl \n"
        b = "demo @ file:///opt/Wheels/BuildA/demo.whl\nnumpy==1.26.4\ntorch==2.3.0\n"
        c = "demo @ file:///opt/Wheels/Builda/demo.whl\nnumpy==1.26.4\ntorch==2.3.0\n"
        self.assertEqual(IN.normalize_freeze(a), IN.normalize_freeze(b))
        self.assertNotEqual(IN.normalize_freeze(b), IN.normalize_freeze(c))
        self.assertEqual(IN.normalize_freeze("Foo_Bar.baz==1\n"), IN.normalize_freeze("foo-bar-baz==1\n"))
        self.assertIn("file:///opt/Wheels/BuildA", IN.normalize_freeze(a))

    def test_caches_logs_outputs_do_not_change_it_sources_do(self):
        card = Card(self.tmp)
        fp0 = IN.fingerprint(card.cfg)
        self.assertNotEqual(fp0["digest"], IN.UNKNOWN, fp0["why"])
        os.makedirs(os.path.join(card.code, "pkg", "__pycache__"))
        for rel in ("pkg/__pycache__/expert.cpython-310.pyc", "pkg/expert.pyc", "run.log", "logs/a.txt",
                    "out_s1/rows.jsonl", "_intake/x.json", "tmp/a.py", "rec/r.bin"):
            p = os.path.join(card.code, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("noise")
        os.makedirs(os.path.join(card.home, "_intake", "runs", "r1"), exist_ok=True)
        with open(os.path.join(card.home, "_intake", "runs", "r1", "readout.json"), "w") as f:
            f.write("{}")
        self.assertEqual(IN.fingerprint(card.cfg)["digest"], fp0["digest"])
        with open(os.path.join(card.code, "pkg", "new_untracked.py"), "w") as f:     # not in git, still counts
            f.write("x = 1\n")
        fp1 = IN.fingerprint(card.cfg)
        self.assertNotEqual(fp1["digest"], fp0["digest"])
        with open(card.env_sh, "a") as f:                                            # managed config file
            f.write("export FW=/x\n")
        self.assertNotEqual(IN.fingerprint(card.cfg)["digest"], fp1["digest"])

    def test_forced_excludes_cannot_be_configured_away(self):
        card = Card(self.tmp)
        # a fingerprint root that contains watch_home: the intake's own outputs never count
        spec = {"root": self.tmp, "mode": "content", "include": ["*.json"]}
        d0, _ = IN.scan(spec, [card.home])
        os.makedirs(os.path.join(card.home, "c9"), exist_ok=True)       # a chain dir: no default rule excludes it
        with open(os.path.join(card.home, "c9", "status.json"), "w") as f:
            f.write("{}")
        self.assertEqual(IN.scan(spec, [card.home])[0], d0)
        self.assertNotEqual(IN.scan(spec, [])[0], d0, "without the forced exclude the same file would count")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_unreadable_file_makes_it_unknown_and_refused(self):
        card = Card(self.tmp)
        p = os.path.join(card.code, "pkg", "secret.py")
        with open(p, "w") as f:
            f.write("x")
        os.chmod(p, 0)
        try:
            fp = IN.fingerprint(card.cfg)
            self.assertEqual(fp["digest"], IN.UNKNOWN)
            IN.write_credential(card.home, {"state": "pass", "run_id": "r", "fp_after": "whatever"})
            why = IN.admission(card.cfg, {"chain": "c"}, card.home)
            self.assertIn("fingerprint unknown", why)
        finally:
            os.chmod(p, 0o644)

    def test_card_identity_and_instance_are_part_of_it(self):
        card = Card(self.tmp)
        fp0 = IN.fingerprint(card.cfg)["digest"]
        g = json.load(open(card.gpu))
        g["gpus"][0]["uuid"] = "GPU-bbbb"
        jdump(card.gpu, g)
        self.assertNotEqual(IN.fingerprint(card.cfg)["digest"], fp0)
        cfg = dict(card.cfg, intake=dict(card.cfg["intake"], instance_id_cmd="false"))
        self.assertEqual(IN.fingerprint(cfg)["digest"], IN.UNKNOWN)


# ------------------------------------------------------------------ the intake run
class IntakeRun(Base):
    def test_pass_then_ordinary_chain_starts_on_the_same_environment(self):
        card = Card(self.tmp)
        plan, rc, out = card.run_intake()
        cred = card.cred()
        self.assertEqual(cred["state"], "pass", (cred, out))
        self.assertEqual(card.n_calls(), 15)
        self.assertEqual(cred["summary"]["passed"], 15)
        self.assertEqual(cred["fp_before"], cred["fp_after"])
        with open(os.path.join(cred["run_dir"], "boxes_line.txt")) as f:
            self.assertIn(plan["run_id"], f.read())
        p2, path = card.ordinary()
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(status(card.cfg, "c1")["state_code"], "done", out)
        self.assertEqual(status(card.cfg, "c1")["intake"]["run_id"], plan["run_id"])

    def test_13_of_15_fails_and_blocks_ordinary_chains(self):
        card = Card(self.tmp)
        card.ctl_set(fail=2)
        card.run_intake()
        self.assertEqual(card.cred()["state"], "fail")
        _, path = card.ordinary()
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(rc, 2, out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "c1.done")))

    def test_new_environment_reruns_all_15_episodes_in_a_new_dir(self):
        card = Card(self.tmp)
        p1, _, _ = card.run_intake()
        self.assertEqual(card.cred()["state"], "pass")
        with open(card.freeze, "a") as f:
            f.write("scipy==1.13.0\n")
        _, path = card.ordinary()
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(rc, 2)
        self.assertIn("pip_freeze", json.dumps(events(card.cfg, "c1"), ensure_ascii=False))
        p2, _, _ = card.run_intake()
        self.assertNotEqual(p1["run_id"], p2["run_id"])
        self.assertEqual(card.n_calls(), 30, "the second intake must run its own 15 episodes")
        with open(card.calls) as f:
            dirs = {ln.split()[0] for ln in f}
        self.assertEqual(len(dirs), 2)
        self.assertEqual(card.cred()["state"], "pass")
        self.assertEqual(card.cred()["run_id"], p2["run_id"])

    def test_environment_changed_during_intake_is_void(self):
        card = Card(self.tmp)
        card.ctl_set(touch_src_at=7)
        card.run_intake()
        cred = card.cred()
        self.assertEqual(cred["state"], "void")
        self.assertIn("paths", cred["why"])

    def test_cancelled_intake_voids_and_old_pass_is_not_reused(self):
        card = Card(self.tmp)
        card.run_intake()
        self.assertEqual(card.cred()["state"], "pass")
        card.ctl_set(ep_s=0.3)
        plan, path = card.intake_plan()
        p = start_watchdog(card.cfg_path, path)
        self.assertTrue(wait_for(lambda: (card.cred() or {}).get("state") == "pending"))
        _, opath = card.ordinary()          # while pending: refused
        rc, _ = run_watchdog(card.cfg_path, opath)
        self.assertEqual(rc, 2)
        with open(os.path.join(chain_dir(card.cfg, plan["chain"]), "STOP"), "w") as f:
            f.write("test\n")
        p.communicate(timeout=60)
        self.assertEqual(card.cred()["state"], "void")
        rc, _ = run_watchdog(card.cfg_path, opath)
        self.assertEqual(rc, 2, "a cancelled intake must not fall back to the earlier pass")

    def test_existing_run_dir_or_edited_plan_is_refused(self):
        card = Card(self.tmp)
        plan, path = card.intake_plan()
        os.makedirs(os.path.expanduser(plan["intake"]["run_dir"]))
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(rc, 2, out)
        self.assertEqual(card.n_calls(), 0)
        plan2, _ = card.intake_plan()
        plan2["steps"][0]["cmd"] = "echo skip; " + plan2["steps"][0]["cmd"]
        self.assertIn("steps differ", IN.check_intake_plan(plan2, card.cfg))
        plan3 = dict(plan2, kind="intake", steps=card.intake_plan()[0]["steps"])
        self.assertIsNotNone(IN.check_intake_plan(plan3, card.cfg))     # steps of another run_id

    def test_up_registers_a_refused_intake_plan(self):
        """An edited intake plan is refused by boobook-up before anything is sent, and the board still sees it."""
        from boobook_watch import up as U
        card = Card(self.tmp)
        plan, _ = card.intake_plan()
        plan["steps"][0]["cmd"] = "echo skip; " + plan["steps"][0]["cmd"]
        path = os.path.join(self.tmp, "edited_intake.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        exp = os.path.join(self.tmp, "expect_up.tsv")
        cfg_path = make_cfg(self.tmp, intake=card.cfg["intake"], display_tz="Europe/Madrid",
                            patrol={"expect_file": exp})[1]
        sent = []
        with redirect_stderr(io.StringIO()):
            rc = U.main(["--config", cfg_path, "box", path], runner=lambda cmd, **kw: sent.append(cmd))
        self.assertEqual(rc, 2)
        self.assertEqual(sent, [], "nothing is copied or started")
        with open(exp, encoding="utf-8") as f:
            rows = [ln for ln in f if "\t%s\t" % plan["chain"] in ln]
        self.assertEqual(len(rows), 1)
        self.assertIn("[refused]", rows[0])

    def test_baseline_source_is_the_intake(self):
        card = Card(self.tmp, noise={"enabled": True})
        plan, _, out = card.run_intake()
        self.assertEqual(card.cred()["state"], "pass", out)
        with open(os.path.join(card.home, "_baseline.json")) as f:
            store = json.load(f)
        (entry,) = store.values()
        self.assertEqual(entry["source"], "intake:%s" % plan["run_id"])
        self.assertEqual(entry["n"], 15)
        self.assertTrue(os.path.exists(os.path.join(plan["intake"]["run_dir"], "boobook_interference.jsonl")))


# ------------------------------------------------------------------ admission at every entry
class Admission(Base):
    def test_every_entry_refuses_without_a_pass(self):
        card = Card(self.tmp)
        plan, path = card.ordinary()
        # start
        env = dict(os.environ, PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", card.cfg_path, "start", path],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("intake", r.stdout)
        # run (direct)
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(rc, 2, out)
        self.assertIn("intake_refused", [e["kind"] for e in events(card.cfg, "c1")])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "c1.done")))
        # boobook-up: the card says no -> no start, one "起链被拒" expect row
        from boobook_watch import up as U
        exp = os.path.join(self.tmp, "expect.tsv")
        cfg_path = make_cfg(self.tmp, intake=card.cfg["intake"], display_tz="Europe/Madrid",
                            patrol={"expect_file": exp})[1]
        sent = []

        def runner(cmd, **kw):
            sent.append(" ".join(cmd))
            rc = 2 if "boobook_watch.intake" in sent[-1] else 0
            return subprocess.CompletedProcess(cmd, rc, "⛔ c1: no intake credential\n" if rc else "", "")
        self.assertEqual(U.main(["--config", cfg_path, "box", path], runner=runner), 2)
        with open(exp, encoding="utf-8") as f:
            rows = [ln for ln in f if "\tc1\t" in ln]
        self.assertEqual(len(rows), 1, "the refused attempt is registered once")
        self.assertIn("[refused]", rows[0])
        self.assertIn("intake", rows[0])
        self.assertFalse(any("boobook_watch.watchdog" in s for s in sent))

    def test_exempt_first_episode_does_not_release_admission(self):
        card = Card(self.tmp)
        _, path = card.ordinary(first_episode={"exempt": "environment setup"})
        rc, out = run_watchdog(card.cfg_path, path)
        self.assertEqual(rc, 2, out)

    def test_gate_rechecks_before_every_new_process(self):
        card = Card(self.tmp)
        card.run_intake()
        f1, f2 = os.path.join(self.tmp, "a.done"), os.path.join(self.tmp, "b.done")
        # step 1 changes the environment; step 2 must not start
        steps = [{"name": "s1", "cmd": "echo '# x' >> %s && touch %s" % (card.env_sh, f1), "done": f1},
                 {"name": "s2", "cmd": "touch %s" % f2, "done": f2}]
        _, path = card.ordinary(steps=steps)
        run_watchdog(card.cfg_path, path)
        st = status(card.cfg, "c1")
        self.assertEqual(st["results"].get("s1"), "ok")
        self.assertEqual(st["results"].get("s2"), "intake_refused", st["results"])
        self.assertFalse(os.path.exists(f2))

    def test_two_intakes_at_once_only_one_runs(self):
        card = Card(self.tmp)
        card.ctl_set(ep_s=0.2)
        (pa, a), (pb, b) = card.intake_plan(), card.intake_plan()
        pa_, pb_ = start_watchdog(card.cfg_path, a), start_watchdog(card.cfg_path, b)
        ra, rb = pa_.wait(timeout=90), pb_.wait(timeout=90)
        self.assertEqual(sorted([ra, rb]), [0, 2], (ra, rb))
        self.assertEqual(card.n_calls(), 15)
        self.assertEqual(card.cred()["state"], "pass")

    def test_adopted_process_is_kept_with_a_warning_nothing_new_starts(self):
        card = Card(self.tmp)
        card.run_intake()
        f1, f2 = os.path.join(self.tmp, "a.done"), os.path.join(self.tmp, "b.done")
        steps = [{"name": "s1", "cmd": "sleep 3; touch %s" % f1, "done": f1},
                 {"name": "s2", "cmd": "touch %s" % f2, "done": f2}]
        _, path = card.ordinary(steps=steps)
        p = start_watchdog(card.cfg_path, path)
        pidf = os.path.join(chain_dir(card.cfg, "c1"), "pids", "s1.pid")
        self.assertTrue(wait_for(lambda: os.path.exists(pidf)))
        p.kill()
        p.wait()
        cred = card.cred()
        IN.write_credential(card.home, dict(cred, state="void", why="test: card changed"))
        rc, out = run_watchdog(card.cfg_path, path)
        kinds = [e["kind"] for e in events(card.cfg, "c1")]
        self.assertIn("adopt", kinds, out)
        self.assertIn("intake_invalid", kinds, out)
        self.assertTrue(os.path.exists(f1), "the adopted process ran to its end")
        self.assertFalse(os.path.exists(f2), "no new process after the credential went void")


class RemoteConfig(Base):
    def test_intake_section_goes_to_the_card(self):
        card = Card(self.tmp)
        self.assertEqual(C.remote_config(card.cfg)["intake"]["seeds"], SEEDS)


if __name__ == "__main__":
    unittest.main()
