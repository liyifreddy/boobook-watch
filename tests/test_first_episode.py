"""First-episode readout gate.
A chain's plan names the file its first episode writes (`first_episode.file`). What the file must say is the
rule list watchdog.first_episode_require; these tests use a strict set (recording read back, an evaluator that
could judge, spec columns written), the same set the gate was built for. Missing file, a missing
item, or the step ending without it -> the step is stopped, no later step starts, ⛔ on the board.
With `watchdog.require_first_episode` on, a plan without `first_episode` (or an explicit `exempt` reason) is refused.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout

from helpers import ROOT, chain_dir, events, make_cfg, run_watchdog, status, tmpdir, write_plan

from boobook_watch import patrol as PT
from boobook_watch import up as UP
from boobook_watch import watchdog as W

# an example runner's first-episode readout, and the strict rule set the tests use
RULES = [{"path": "rec_readback.ok", "op": "true"}, {"path": "evaluator.available", "op": "true"},
         {"path": "evaluator.result", "op": "not_null"}, {"path": "spec.spec_ok", "op": "true"},
         {"path": "ok", "op": "true"}]
NO_SPEC = [r for r in RULES if not r["path"].startswith("spec.")]
GOOD = {"ok": True,
        "rec_readback": {"ok": True, "file": "ep0.jsonl", "path": "/x/rec/ep0.jsonl",
                         "kinds": {"header": 1, "step": 120, "plan": 3, "event": 4, "judge": 1, "footer": 1}},
        "evaluator": {"available": True, "tool_version": "0.34", "result": True, "official": True,
                         "cols": {"strict_ok": True, "e8_strict": None, "rp_strict": None, "strict_fail_by": None,
                                  "main62": "ok", "kind62": "ok"},
                         "note": "E8 / relative relations need the whole batch"},
        "spec": {"spec_ok": True, "grasp_mode": "pinch", "dart": 0.1},
        "task": "pick_cube", "seed": 1001, "arm": "arm_a", "rows_success": 1, "rows_strict_self": 1,
        "plan_status": "ok", "t": 1793879856}


def variant(**over):
    d = json.loads(json.dumps(GOOD))
    for k, v in over.items():
        sect, _, key = k.partition("__")
        if key:
            d[sect][key] = v
        elif v is None:
            d.pop(sect)
        else:
            d[sect] = v
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.out)
        self.readout = os.path.join(self.out, "first_episode_check.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, **wd):
        base = {"require_first_episode": True, "first_episode_wait_min": 0.05, "first_episode_require": RULES}
        base.update(wd)
        exp = os.path.join(self.tmp, "expect.tsv")
        if not os.path.exists(exp):
            open(exp, "w").close()
        return make_cfg(self.tmp, watchdog=base, patrol={"expect_file": exp})

    def write_readout_cmd(self, content, then="sleep 0.5"):
        src = os.path.join(self.tmp, "readout_src.json")
        with open(src, "w") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return "sleep 0.3; cp %s %s.tmp; mv %s.tmp %s; %s" % (src, self.readout, self.readout, self.readout, then)

    def plan(self, chain, ep1_cmd, fe="default", continue_on_fail=True):
        """s1 = first episode (first_episode.cmd, writes the readout) + the rest of s1 (the step's cmd); then s2."""
        p = {"chain": chain, "gpus": [], "continue_on_fail": continue_on_fail, "steps": [
            {"name": "s1", "cmd": "echo x >> %s/s1_rest; touch %s/s1.DONE" % (self.out, self.out),
             "done": os.path.join(self.out, "s1.DONE")},
            {"name": "s2", "cmd": "echo x >> %s/s2_ran; touch %s/s2.DONE" % (self.out, self.out),
             "done": os.path.join(self.out, "s2.DONE")}]}
        if fe == "default":
            p["first_episode"] = {"file": self.readout, "cmd": ep1_cmd}
        elif fe is not None:
            p["first_episode"] = fe
        return write_plan(self.tmp, p)

    def rest_ran(self):
        return os.path.exists(os.path.join(self.out, "s1_rest"))

    def kinds(self, cfg, chain):
        return [e["kind"] for e in events(cfg, chain)]

    def s2_ran(self):
        return os.path.exists(os.path.join(self.out, "s2_ran"))


class Registration(Base):
    def test_plan_without_first_episode_is_refused_at_start(self):
        cfg, path = self.cfg()
        pp = self.plan("nofe", "true", fe=None)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = W.main(["--config", path, "start", pp])
        self.assertEqual(rc, 2)
        self.assertIn("first episode", buf.getvalue())
        self.assertFalse(os.path.exists(os.path.join(chain_dir(cfg, "nofe"), "status.json")), "nothing registered")

    def test_run_without_first_episode_starts_nothing(self):
        cfg, path = self.cfg()
        pp = self.plan("nofe2", "echo x >> %s/s1_ran" % self.out, fe=None)
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(rc, 2, out)
        self.assertFalse(os.path.exists(os.path.join(self.out, "s1_ran")))
        self.assertIn("first_episode_refused", self.kinds(cfg, "nofe2"))

    def test_up_refuses_before_writing_expect(self):
        cfg, path = self.cfg()
        pp = self.plan("nofe3", "true", fe=None)
        calls = []
        with redirect_stdout(io.StringIO()):
            rc = UP.main(["--config", path, "gpu-a", pp], runner=lambda cmd, **kw: calls.append(cmd))
        self.assertEqual(rc, 2)
        self.assertEqual(calls, [], "nothing sent to the machine")
        with open(cfg["patrol"]["expect_file"], encoding="utf-8") as f:
            rows = [ln for ln in f if "nofe3" in ln]
        self.assertEqual(len(rows), 1, "a refused plan is still registered once")
        self.assertIn("[refused]", rows[0])

    def test_explicit_exemption_with_reason_runs(self):
        cfg, path = self.cfg()
        pp = self.plan("ex", "true", fe={"exempt": "environment setup, no episodes"})
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(rc, 0, out)
        self.assertEqual(status(cfg, "ex")["results"], {"s1": "ok", "s2": "ok"})
        self.assertIn("first_episode_exempt", self.kinds(cfg, "ex"))

    def test_not_required_by_default(self):
        cfg, path = make_cfg(self.tmp)
        pp = self.plan("off", "true", fe=None)
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(rc, 0, out)
        self.assertEqual(status(cfg, "off")["results"], {"s1": "ok", "s2": "ok"})


class Gate(Base):
    def test_good_readout_lets_the_chain_go_on(self):
        cfg, path = self.cfg()
        pp = self.plan("good", self.write_readout_cmd(GOOD))
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(rc, 0, out)
        self.assertEqual(status(cfg, "good")["results"], {"s1": "ok", "s2": "ok"})
        self.assertIn("first_episode_ok", self.kinds(cfg, "good"))
        self.assertTrue(self.rest_ran())
        self.assertEqual(status(cfg, "good")["first_episode"]["state"], "ok")

    def bad_case(self, chain, s1_cmd, *frags):
        cfg, path = self.cfg()
        pp = self.plan(chain, s1_cmd)
        t0 = time.time()
        rc, out = run_watchdog(path, pp, timeout=30)
        st = status(cfg, chain)
        self.assertEqual(st["results"].get("s1"), "first_episode_bad", st["results"])
        self.assertFalse(self.s2_ran(), "a later step started although the first episode readout was not right")
        self.assertFalse(self.rest_ran(), "the rest of the gated step started although the first episode readout was not right")
        self.assertNotIn("s2", st["results"])
        self.assertTrue(os.path.exists(os.path.join(chain_dir(cfg, chain), "CHAIN_FAIL")))
        bad = [e for e in events(cfg, chain) if e["kind"] == "first_episode_bad"]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]["level"], "⛔")
        for f in frags:
            self.assertIn(f, bad[0]["text"])
        self.assertEqual(st["first_episode"]["state"], "bad")
        return cfg, time.time() - t0

    def test_readback_not_ok_stops_the_chain(self):
        d = variant(ok=False, rec_readback__ok=False, rec_readback__reason="footer missing")
        self.bad_case("rb", self.write_readout_cmd(d, then="sleep 20"), "rec_readback", "footer missing")

    def test_tools_that_cannot_judge_stop_the_chain(self):
        d = variant(ok=False, evaluator__available=False, evaluator__result=None,
                    evaluator__reason="no evaluator on this box")
        self.bad_case("ts", self.write_readout_cmd(d, then="sleep 20"), "evaluator", "no evaluator")

    def test_missing_tools_section_stops_the_chain(self):
        self.bad_case("ts2", self.write_readout_cmd(variant(evaluator=None), then="sleep 20"), "evaluator")

    def test_spec_columns_not_there_yet_stop_the_chain(self):
        d = variant(spec={"spec_ok": None, "reason": "spec columns not implemented"})
        self.bad_case("sp", self.write_readout_cmd(d, then="sleep 20"), "spec_ok", "not implemented")

    def test_checks_can_leave_spec_out_for_now(self):
        cfg, path = self.cfg(first_episode_require=NO_SPEC)
        d = variant(spec={"spec_ok": None, "reason": "spec columns not implemented"})
        pp = self.plan("nospec", self.write_readout_cmd(d))
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(status(cfg, "nospec")["results"], {"s1": "ok", "s2": "ok"}, out)
        self.assertIn("first_episode_ok", self.kinds(cfg, "nospec"))

    def test_the_two_checks_still_hold_without_spec(self):
        cfg, path = self.cfg(first_episode_require=NO_SPEC)
        d = variant(ok=False, rec_readback__ok=False, rec_readback__reason="footer missing",
                    spec={"spec_ok": None, "reason": "spec columns not implemented"})
        pp = self.plan("nospec2", self.write_readout_cmd(d, then="sleep 20"))
        run_watchdog(path, pp, timeout=30)
        bad = [e for e in events(cfg, "nospec2") if e["kind"] == "first_episode_bad"]
        self.assertEqual(len(bad), 1)
        self.assertIn("rec_readback", bad[0]["text"])
        self.assertNotIn("spec_ok", bad[0]["text"], "spec is not checked when it is left out")
        self.assertFalse(self.s2_ran())

    def test_unknown_check_name_is_refused(self):
        cfg, path = self.cfg(first_episode_require=RULES + [{"path": "evaluator.result", "op": "truthy"}])
        pp = self.plan("typo", "true")
        with redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(W.main(["--config", path, "start", pp]), 2)
        self.assertIn("truthy", buf.getvalue())

    def test_a_failed_episode_with_a_complete_readout_goes_on(self):
        cfg, path = self.cfg()
        d = variant(evaluator__result=False, evaluator__official=False, rows_success=0)
        pp = self.plan("fail1", self.write_readout_cmd(d))
        rc, out = run_watchdog(path, pp, timeout=30)
        self.assertEqual(status(cfg, "fail1")["results"], {"s1": "ok", "s2": "ok"}, "the gate is about the readout, not success")

    def test_missing_datagen_column_is_named(self):
        cfg, _ = self.cfg(first_episode_require=RULES + [{"path": "spec." + c, "op": "not_null"}
                                                         for c in ("grasp_mode", "dart", "variant")])
        pp = self.plan("dg", self.write_readout_cmd(GOOD, then="sleep 20"))
        rc, out = run_watchdog(cfg["_path"], pp, timeout=30)
        bad = [e for e in events(cfg, "dg") if e["kind"] == "first_episode_bad"]
        self.assertEqual(len(bad), 1, out)
        self.assertIn("variant", bad[0]["text"])
        self.assertFalse(self.s2_ran())

    def test_no_file_in_time_stops_the_step(self):
        cfg, secs = self.bad_case("late", "sleep 20", self.readout)
        self.assertLess(secs, 15, "the running step was stopped, not waited out")

    def test_step_ending_without_the_file_is_not_ok(self):
        self.bad_case("gone", "true", self.readout)

    def test_unreadable_file_is_bad_after_the_wait(self):
        self.bad_case("junk", self.write_readout_cmd("{not json", then="sleep 20"), "JSON")

    def test_continue_on_fail_does_not_open_the_gate(self):
        cfg, path = self.cfg()
        pp = self.plan("cof", "true", continue_on_fail=True)
        run_watchdog(path, pp, timeout=30)
        self.assertFalse(self.s2_ran())


class SameStep(Base):
    """Third review, item 3: a step that collects episodes back to back must not reach episode 2 on a bad readout."""

    def markers(self):
        return os.path.join(self.out, "episode1_done"), os.path.join(self.out, "episode2_ran")

    def test_one_command_for_all_episodes_is_refused(self):
        cfg, path = self.cfg(first_episode_wait_min=0.01)
        ep1, ep2 = self.markers()
        for case in ("missing", "bad_readback"):
            after = "echo started > %s; sleep 2" % ep2
            if case == "bad_readback":
                after = self.write_readout_cmd(variant(ok=False, rec_readback__ok=False), then=after)
            pp = write_plan(self.tmp, {"chain": "one_" + case, "gpus": [], "first_episode": {"file": self.readout},
                                       "steps": [{"name": "s1", "cmd": "echo finished > %s; %s" % (ep1, after),
                                                  "done": os.path.join(self.out, "s1.DONE")}]})
            rc, out = run_watchdog(path, pp, timeout=15)
            self.assertEqual(rc, 2, out)
            self.assertFalse(os.path.exists(ep2), "%s: episode 2 started inside the step" % case)
            self.assertIn("first_episode.cmd", events(cfg, "one_" + case)[-1]["text"])

    def test_split_first_episode_blocks_episode_two(self):
        cfg, path = self.cfg(first_episode_wait_min=0.01)
        ep1, ep2 = self.markers()
        for case in ("missing", "bad_readback"):
            first = "echo finished > %s" % ep1
            if case == "bad_readback":
                first = "echo finished > %s; %s" % (ep1, self.write_readout_cmd(variant(ok=False, rec_readback__ok=False), then="true"))
            pp = write_plan(self.tmp, {"chain": "split_" + case, "gpus": [],
                                       "first_episode": {"file": self.readout, "cmd": first},
                                       "steps": [{"name": "s1", "cmd": "echo started > %s; touch %s/s1.DONE" % (ep2, self.out),
                                                  "done": os.path.join(self.out, "s1.DONE")}]})
            run_watchdog(path, pp, timeout=15)
            self.assertTrue(os.path.exists(ep1), case)
            self.assertFalse(os.path.exists(ep2), "%s: episode 2 started before the readout was checked" % case)
            self.assertEqual(status(cfg, "split_" + case)["results"], {"s1": "first_episode_bad"})

    def test_split_first_episode_good_goes_on_to_episode_two(self):
        cfg, path = self.cfg()
        ep1, ep2 = self.markers()
        first = "echo finished > %s; %s" % (ep1, self.write_readout_cmd(GOOD, then="true"))
        pp = write_plan(self.tmp, {"chain": "split_ok", "gpus": [], "first_episode": {"file": self.readout, "cmd": first},
                                   "steps": [{"name": "s1", "cmd": "test -e %s && echo started > %s; touch %s/s1.DONE" % (self.readout, ep2, self.out),
                                              "done": os.path.join(self.out, "s1.DONE")}]})
        rc, out = run_watchdog(path, pp, timeout=15)
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.exists(ep2))
        self.assertEqual(status(cfg, "split_ok")["results"], {"s1": "ok"})

    def test_restart_with_a_good_readout_does_not_rerun_the_first_episode(self):
        cfg, path = self.cfg()
        with open(self.readout, "w") as f:
            json.dump(GOOD, f)
        pp = self.plan("again", "echo x >> %s/ep1_runs" % self.out)
        rc, out = run_watchdog(path, pp, timeout=15)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.out, "ep1_runs")))
        self.assertTrue(self.rest_ran())
        self.assertTrue(self.s2_ran())


class Board(unittest.TestCase):
    def test_bad_first_episode_is_red_on_the_board(self):
        tmp = tmpdir()
        try:
            cfg = make_cfg(tmp)[0]
            now = int(time.time())
            ev = {"epoch": now, "level": "⛔", "kind": "first_episode_bad", "text": "first episode readout incomplete"}
            c = {"dir": "/w/c", "watchdog_alive": False, "step_alive": False, "log_age_s": 10, "flags": ["CHAIN_FAIL"],
                 "status": {"chain": "c", "state": "done_with_failures", "state_code": "done_with_failures", "owner": "alice",
                            "heartbeat_epoch": now, "first_episode": {"state": "bad", "why": "recording_readback_ok"}},
                 "events": [ev]}
            d = {"now": now, "host": "h", "gpu": [], "gpu_apps": [], "disk": {}, "chains": [c], "loadavg": None, "procs": None}
            r = PT.judge_host("h", d, None, [], cfg)
            self.assertTrue(any("first episode" in s for s in r["stop"]), r["stop"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
