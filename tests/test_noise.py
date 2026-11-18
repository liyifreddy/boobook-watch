"""Compute noise floor (design: deliverable section 14 ②, acceptance rows 3, 4 and 5).
Fake producer JSONL, fake GPU process lists; the tracker is driven tick by tick with explicit times."""
import json
import os
import shutil
import time
import unittest

from helpers import chain_dir, make_cfg, run_watchdog, tmpdir, write_plan

from boobook_watch import noise as NZ
from boobook_watch import patrol as PT


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.cfg = make_cfg(self.tmp, noise={"enabled": True, "k": 3, "window": 3, "slow_pct": 30, "gap_s": 60})[0]
        self.prod = os.path.join(self.tmp, "out", "episodes.jsonl")
        os.makedirs(os.path.dirname(self.prod))
        self.chome = os.path.join(self.tmp, "watch", "c1")
        os.makedirs(self.chome)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tracker(self, key="k1", **kw):
        return NZ.Tracker(self.cfg, "c1", "c1", self.chome, os.path.join(self.tmp, "watch"), key, **kw)

    def step(self, tr, phase="rest", attempt=1, spec=None):
        st = {"name": "s1", "out": os.path.join(self.tmp, "out"),
              "episodes": spec or {"file": self.prod, "id": ["episode_file"]}}
        tr.start_step(st, phase, attempt, [0])

    def ep(self, name, t0, t1, raw=None, **extra):
        with open(self.prod, "a") as f:
            f.write(raw if raw is not None else json.dumps(dict({"episode_file": name, "t_start": t0, "t_end": t1}, **extra)) + "\n")

    OURS = ({"pid": 1, "mem_mb": 2500, "gpu_index": 0},)   # our step, listed: the card's memory adds up

    def tick(self, tr, now, apps=None, ok=True, cpu=True, our=(1,)):
        gpu = [{"index": 0, "util": 50, "mem_mb": 3000, "mem_total_mb": 48000}] if ok else []
        apps = self.OURS if apps is None else apps
        tr.tick(now, [0], gpu, list(apps), None if ok else "nvidia-smi failed", cpu, set(our), all_cards=[0])

    def side(self):
        return os.path.join(self.tmp, "out", NZ.SIDE)


# ------------------------------------------------------------------ 3. per-episode timing
class Timing(Base):
    def test_only_producer_records_give_durations(self):
        tr = self.tracker()
        self.step(tr)
        self.ep("e1", 100.0, 110.0)
        self.ep(None, None, None, raw=json.dumps({"episode_file": "e2", "t_start": 111.0}) + "\n")   # no end time
        self.tick(tr, 120.0)
        by = {e["episode_id"]: e for e in tr.episodes}
        self.assertEqual(by["e1"]["dur_s"], 10.0)
        self.assertEqual((by["e2"]["timing"], by["e2"]["dur_s"]), ("unknown", None))

    def test_several_episodes_in_one_poll_keep_their_own_times(self):
        tr = self.tracker()
        self.step(tr)
        for i in range(4):
            self.ep("e%d" % i, 100.0 + 5 * i, 103.0 + 5 * i)
        self.tick(tr, 130.0)       # one 30 s poll, four episodes
        self.assertEqual([e["dur_s"] for e in tr.episodes], [3.0] * 4)

    def test_half_written_line_waits_for_the_rest(self):
        tr = self.tracker()
        self.step(tr)
        line = json.dumps({"episode_file": "e1", "t_start": 1.0, "t_end": 2.0})
        self.ep(None, None, None, raw=line[:20])
        self.tick(tr, 10.0)
        self.assertEqual(tr.episodes, [])
        self.ep(None, None, None, raw=line[20:] + "\n")
        self.tick(tr, 11.0)
        self.assertEqual([e["episode_id"] for e in tr.episodes], ["e1"])

    def test_no_producer_file_means_no_invented_timing(self):
        tr = self.tracker()
        self.step(tr, spec={"file": os.path.join(self.tmp, "nope.jsonl")})
        self.tick(tr, 10.0)
        self.tick(tr, 40.0)
        self.assertEqual(tr.episodes, [])

    def test_ids_do_not_collide_across_attempts_rounds_and_resume(self):
        tr = self.tracker()
        spec = {"file": self.prod, "id": ["episode_file"]}
        self.step(tr, phase="first_episode", attempt=1, spec=spec)
        self.ep("r1_s11.h5", 1, 2, round=1, seed=11)
        self.tick(tr, 3)
        self.step(tr, phase="rest", attempt=1, spec=spec)
        self.ep("r1_s12.h5", 3, 4, round=1, seed=12)
        self.ep("r2_s11.h5", 4, 5, round=2, seed=11)
        self.tick(tr, 6)
        self.step(tr, phase="rest", attempt=2, spec=spec)         # crash re-run, --resume
        self.ep("r1_s12.h5", 7, 8, round=1, seed=12)
        self.tick(tr, 9)
        keys = [(e["phase"], e["attempt"], e["episode_id"]) for e in tr.episodes]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(keys[0], ("first_episode", 1, "r1_s11.h5"))
        self.assertEqual({e["round"] for e in tr.episodes}, {1, 2})

    def test_rewritten_producer_file_is_read_again_without_double_counting(self):
        tr = self.tracker()
        self.step(tr)
        self.ep("e1", 1, 2)
        self.ep("e2", 3, 4)
        self.tick(tr, 5)
        with open(self.prod, "w") as f:      # producer started its file over (counter went back)
            f.write(json.dumps({"episode_file": "e1", "t_start": 1, "t_end": 2}) + "\n")
        self.ep("e3", 6, 7)
        self.tick(tr, 8)
        self.assertEqual([e["episode_id"] for e in tr.episodes], ["e1", "e2", "e3"])

    def test_restart_keeps_reading_where_it_stopped(self):
        tr = self.tracker()
        self.step(tr)
        self.ep("e1", 1, 2)
        self.tick(tr, 3)
        tr2 = self.tracker()          # watchdog restarted
        self.step(tr2)
        self.ep("e2", 4, 5)
        self.tick(tr2, 6)
        self.assertEqual([e["episode_id"] for e in tr2.episodes], ["e1", "e2"])


# ------------------------------------------------------------------ 4. who is on the card, observation quality
class Attribution(Base):
    def test_three_kinds_per_card(self):
        me = os.getpid()     # visible, not in our group: the same user's other job is still "confirmed_other"
        per = NZ.classify([{"pid": 1, "mem_mb": 10, "gpu_index": 0}, {"pid": me, "mem_mb": 20, "gpu_index": 0},
                           {"pid": 999999, "mem_mb": 30, "gpu_index": 0, "visible": False},
                           {"pid": 999998, "mem_mb": 40, "gpu_index": 1, "visible": False}],
                          [0], our_pids={1}, all_cards=[0, 1])
        self.assertEqual([a["pid"] for a in per[0]["ours"]], [1])
        self.assertEqual([a["pid"] for a in per[0]["confirmed_other"]], [me])
        self.assertEqual([a["pid"] for a in per[0]["unknown"]], [999999], "another card's process is not ours to judge")

    def test_missing_observations_are_written_as_missing(self):
        tr = self.tracker()
        self.step(tr)
        self.tick(tr, 1.0, cpu=False)
        self.assertEqual(tr.last_obs["cpu"], "missing")
        self.assertEqual(tr.last_obs["pmon"], "off")             # pmon is not sampled at all: "off", not a failure
        self.assertEqual(tr.status()["obs"]["pmon"], "off")

    def test_failed_sample_with_empty_list_is_not_verified(self):
        tr = self.tracker()
        self.step(tr)
        for i in range(3):
            self.ep("e%d" % i, 10 * i, 10 * i + 8)
            self.tick(tr, 10 * i + 4, ok=False)         # nvidia-smi failed: no process list at all
            self.tick(tr, 10 * i + 9, ok=False)
        self.assertEqual(tr.baseline["quality"], "limited")

    def test_verified_needs_every_observation_and_every_process_known(self):
        tr = self.tracker()
        self.step(tr)
        for i in range(3):
            self.ep("e%d" % i, 10 * i, 10 * i + 8)
            self.tick(tr, 10 * i + 4)
            self.tick(tr, 10 * i + 9)
        self.assertEqual(tr.baseline["quality"], "verified")
        self.assertEqual(tr.baseline["n"], 3)

    def test_unknown_process_makes_the_baseline_limited(self):
        tr = self.tracker()
        self.step(tr)
        for i in range(3):
            self.ep("e%d" % i, 10 * i, 10 * i + 8)
            self.tick(tr, 10 * i + 4, apps=[{"pid": 999999, "mem_mb": 2870, "gpu_index": 0, "visible": False}])
            self.tick(tr, 10 * i + 9)
        self.assertEqual(tr.baseline["quality"], "limited")

    def test_no_baseline_yet_is_pending_not_clean(self):
        tr = self.tracker()
        self.step(tr)
        self.ep("e0", 0, 8)
        self.tick(tr, 9)
        self.assertEqual(tr.status()["baseline"]["quality"], "pending")
        board = PT.judge_host("h", self.probe_data(tr.status()), None, [], self.cfg)
        self.assertTrue(any("pending" in p for p in board["para"]), board["para"])

    def probe_data(self, noise):
        now = int(time.time())
        st = {"chain": "c1", "state": "running", "state_code": "running", "owner": "a", "heartbeat_epoch": now,
              "gpus_watched": [0], "noise": noise}
        return {"now": now, "host": "h", "gpu": [{"index": 0, "util": 50, "mem_mb": 3000, "mem_total_mb": 48000},
                                                 {"index": 1, "util": 0, "mem_mb": 2870, "mem_total_mb": 48000}],
                "gpu_apps": [{"pid": 999998, "mem_mb": 2870, "visible": False, "ours": False, "gpu_index": 1}],
                "disk": {}, "loadavg": [1, 1, 1], "ncpu": 64, "procs": {"top": [], "cpu_pct_others": 0},
                "chains": [{"dir": "/w/c1", "watchdog_alive": True, "step_alive": True, "log_age_s": 5, "flags": [],
                            "status": st, "events": []}]}

    def test_other_card_unwatched_memory_still_warns(self):
        tr = self.tracker()
        r = PT.judge_host("h", self.probe_data(tr.status()), None, [], self.cfg)
        self.assertTrue(any("GPU 1" in w for w in r["warn"]), r["warn"])


# ------------------------------------------------------------------ 5. marks
class Marks(Base):
    def baseline_then(self, tr, durs, t=100.0, apps_from=None, apps=()):
        for i, d in enumerate(durs):
            self.ep("e%d" % i, t, t + d)
            now_apps = list(self.OURS) + list(apps) if apps_from is not None and i >= apps_from else None
            self.tick(tr, t + d / 2, apps=now_apps)
            self.tick(tr, t + d + 0.5, apps=now_apps)
            t += d + 1
        return t

    def test_slow_is_judged_three_episodes_late_and_marks_them_back(self):
        tr = self.tracker()
        self.step(tr)
        self.baseline_then(tr, [10, 10, 10, 15, 15, 15])
        self.assertEqual(tr.baseline["median_s"], 10)
        (iv,) = [v for v in tr.open.values()]
        self.assertEqual(iv["reasons"][0]["kind"], "slow")
        # the median of the last 3 crosses baseline x 1.3 at e4 (two slow of three): judged late, marked back to
        # the first episode of that window
        self.assertEqual(iv["reasons"][0]["window"], ["e2", "e3", "e4"])
        self.assertEqual(iv["t_start"], 100.0 + 2 * 11)
        m = NZ.marks(self.side(), ["e0", "e1", "e2", "e3", "e4", "e5"])
        self.assertEqual(sorted(m["marked"]), ["e2", "e3", "e4", "e5"])
        self.assertEqual(m["clean"], ["e0", "e1"])

    def test_foreign_process_from_mid_episode_marks_that_episode(self):
        tr = self.tracker()
        self.step(tr)
        me = os.getpid()
        self.baseline_then(tr, [10, 10, 10, 10], apps_from=3, apps=[{"pid": me, "mem_mb": 9000, "gpu_index": 0}])
        m = NZ.marks(self.side(), ["e2", "e3"])
        self.assertIn("e3", m["marked"])
        self.assertEqual(m["clean"], ["e2"])
        (iv,) = tr.open.values()
        self.assertEqual(iv["reasons"][0]["kind"], "other_proc")
        self.assertIsNone(iv["reasons"][0]["sm_pct"])

    def test_restart_with_an_open_interval(self):
        tr = self.tracker()
        self.step(tr)
        me = os.getpid()
        self.baseline_then(tr, [10, 10, 10, 10], apps_from=3, apps=[{"pid": me, "mem_mb": 9000, "gpu_index": 0}])
        last = tr.last_sample
        tr2 = self.tracker()          # watchdog restarted 5 minutes later; the interval is still open
        tr2.resume(last + 300)
        self.step(tr2)
        self.assertEqual(len(tr2.open), 1)
        self.tick(tr2, last + 301)    # foreign process gone
        _, ivs, gaps = NZ.read_sidecar(os.path.join(self.chome, NZ.SIDE))
        (iv,) = ivs.values()
        self.assertEqual(iv["closed_by"], "restart")
        self.assertEqual(iv["t_end"], last + 301)
        self.assertEqual([g["why"] for g in gaps], ["watchdog down"])

    def test_missing_sidecar_or_unmatched_episode_is_said_not_clean(self):
        m = NZ.marks(os.path.join(self.tmp, "none.jsonl"), ["e1"])
        self.assertEqual((m["sidecar"], m["unmatched"], m["clean"]), ("missing", ["e1"], []))
        tr = self.tracker()
        self.step(tr)
        self.baseline_then(tr, [10])
        m = NZ.marks(self.side(), ["e0", "nope"])
        self.assertEqual((m["unmatched"], m["clean"]), (["nope"], ["e0"]))

    def test_open_interval_shows_yellow_on_the_board(self):
        tr = self.tracker()
        self.step(tr)
        self.baseline_then(tr, [10, 10, 10, 15, 15, 15])
        r = PT.judge_host("h", Attribution.probe_data(self, tr.status()), None, [], self.cfg)
        self.assertTrue(any("may be disturbed" in w for w in r["warn"]), r["warn"])


class Watchdog(Base):
    def test_chain_with_a_foreign_gpu_process_writes_a_sidecar(self):
        gpu = os.path.join(self.tmp, "fake_gpu.json")
        with open(gpu, "w") as f:
            json.dump({"gpus": [{"index": 0, "util": 50, "mem_mb": 100, "mem_total_mb": 24000}],
                       "apps": [{"pid": os.getpid(), "mem_mb": 100, "gpu_index": 0}]}, f)
        out = os.path.join(self.tmp, "run_out")
        flag = os.path.join(self.tmp, "s1.done")
        prod = os.path.join(out, "eps.jsonl")
        cmd = ("mkdir -p {o} && for i in 1 2 3; do t0=$(date +%s.%N); sleep 0.3; "
               "echo \"{{\\\"episode_file\\\": \\\"e$i\\\", \\\"t_start\\\": $t0, \\\"t_end\\\": $(date +%s.%N)}}\" >> {p}; "
               "done; touch {f}").format(o=out, p=prod, f=flag)
        plan = {"chain": "nz1", "gpus": [0], "noise_key": {"task": "t"},
                "steps": [{"name": "s1", "cmd": cmd, "done": flag, "out": out,
                           "episodes": {"file": prod, "id": ["episode_file"]}}]}
        rc, log = run_watchdog(make_cfg(self.tmp, noise={"enabled": True})[1], write_plan(self.tmp, plan))
        self.assertEqual(rc, 0, log)
        eps, ivs, _ = NZ.read_sidecar(os.path.join(out, NZ.SIDE))
        self.assertEqual(sorted(eps), ["e1", "e2", "e3"])
        self.assertTrue(all(e["timing"] == "exact" for e in eps.values()))
        self.assertTrue(any(r["kind"] == "other_proc" for iv in ivs.values() for r in iv["reasons"]), ivs)
        self.assertTrue(os.path.exists(os.path.join(chain_dir(self.cfg, "nz1"), NZ.SIDE)))


if __name__ == "__main__":
    unittest.main()
