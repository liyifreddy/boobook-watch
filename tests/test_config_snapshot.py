"""Config loading (example values), time zone, input files, and the machine snapshot."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

from helpers import EXAMPLE, ROOT, make_cfg, tmpdir

from boobook_watch import config as C
from boobook_watch import patrol as PT
from boobook_watch import probe as P
from boobook_watch import snapshot as SN


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_example_config_loads_and_resolves_paths(self):
        cfg = C.load(EXAMPLE)
        self.assertEqual(cfg["patrol"]["hosts_file"], os.path.join(ROOT, "examples", "hosts.example.tsv"))
        self.assertIsNone(cfg["display_tz"])
        for p in ("basic", "with_fallback", "cpu_only"):
            with open(os.path.join(ROOT, "examples", "plans", p + ".json"), encoding="utf-8") as f:
                plan = json.load(f)
            self.assertTrue(all("done" in s and "cmd" in s for s in plan["steps"]))

    def test_local_time_zone_by_default(self):
        cfg = C.load(EXAMPLE)
        ts = time.time()
        self.assertEqual(C.to_dt(ts, cfg).utcoffset(), C.to_dt(ts, {}).utcoffset())
        env = dict(os.environ, TZ="Asia/Tokyo", PYTHONPATH=ROOT)
        code = "from boobook_watch import config as C; print(C.to_dt(0, C.load(%r)).utcoffset())" % EXAMPLE
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "9:00:00")

    def test_explicit_zone_and_parsing(self):
        cfg = {"display_tz": "Asia/Tokyo"}
        e = C.parse_time("2026-01-02T08:30", cfg)
        self.assertEqual(C.to_dt(e, cfg).strftime("%H:%M"), "08:30")
        self.assertIsNone(C.parse_time("soon", cfg))

    def test_hosts_and_expect_files(self):
        cfg = C.load(EXAMPLE)
        self.assertEqual(PT.read_hosts(cfg), ["gpu-a"])            # 'no' rows are not patrolled
        rows = PT.read_expect(cfg["patrol"]["expect_file"], cfg)
        self.assertEqual(rows[0]["chain"], "nightly_eval")
        p = os.path.join(self.tmp, "e.tsv")
        with open(p, "w") as f:
            f.write("chain\thost\towner\nX\tgpu-z\tdan\n")             # a header row reorders the columns
        rows = PT.read_expect(p, cfg)
        self.assertEqual((rows[0]["host"], rows[0]["chain"], rows[0]["owner"]), ("gpu-z", "X", "dan"))
        with open(p, "w") as f:
            f.write("box\t\u94fe\tdir\nm9\tY\t/data/w\n")    # header with non-English names is skipped, order kept
        self.assertEqual([(r["host"], r["chain"]) for r in PT.read_expect(p, cfg)], [("m9", "Y")])
        cfg2, _ = make_cfg(self.tmp, patrol={"hosts_cmd": "printf 'm1\\n# off\\nm2\\n'"})
        self.assertEqual(PT.read_hosts(cfg2), ["m1", "m2"])


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ours_versus_others(self):
        home = os.path.join(self.tmp, "watch")
        os.makedirs(os.path.join(home, "c", "pids"))
        mine = subprocess.Popen(["sleep", "30"], start_new_session=True)
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            time.sleep(0.1)
            with open(os.path.join(home, "c", "pids", "s.pid"), "w") as f:
                f.write("%d %s\n" % (mine.pid, P.proc_start(mine.pid)))
            pr = P.processes([home], sample_s=0.05)
            self.assertIn(mine.pid, pr["ours_pgids"])
            self.assertNotIn(other.pid, pr["ours_pgids"])
            apps = P.label_apps([{"pid": mine.pid, "mem_mb": 100}, {"pid": other.pid, "mem_mb": 9000}], pr)
            self.assertEqual([a["ours"] for a in apps], [True, False])
        finally:
            for p in (mine, other):
                p.kill()
                p.wait()

    def test_contention_reasons(self):
        snap = {"gpu_apps": [{"mem_mb": 4000, "visible": True, "ours": False}, {"mem_mb": 9000, "ours": True}],
                "procs": {"cpu_pct_others": 250}, "loadavg": [12.0, 1, 1], "ncpu": 4}
        self.assertEqual([k for k, _ in P.contention(snap)], ["gpu", "cpu", "load"])
        unmatched = {"gpu_apps": [{"mem_mb": 4000, "visible": False, "ours": False}], "procs": {}, "loadavg": [0.1], "ncpu": 4}
        self.assertEqual(P.contention(unmatched), [], "a PID not found on the machine is unidentified, not someone else's")
        self.assertEqual(P.contention({"gpu_apps": [], "procs": {}, "loadavg": [0.1], "ncpu": 4}), [])

    def test_snapshot_cli_writes_one_file(self):
        cfg, path = make_cfg(self.tmp)
        out = os.path.join(self.tmp, "run1", "machine_snapshot.json")
        self.assertEqual(SN.main(["--config", path, "--out", out, "--tag", "exp-001"]), 0)
        with open(out, encoding="utf-8") as f:
            snap = json.load(f)
        self.assertEqual(snap["exp_id"], "exp-001")
        for k in ("gpu", "gpu_apps", "loadavg", "ncpu", "procs", "contention", "mem"):
            self.assertIn(k, snap)


if __name__ == "__main__":
    unittest.main()
