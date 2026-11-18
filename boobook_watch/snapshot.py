#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Machine snapshot: "what else was on this machine while my run ran?"

  boobook-snapshot [--config C] --out RUN_DIR/machine_snapshot.json [--tag EXP_ID] [--home DIR ...]

Writes one JSON next to your experiment record: GPUs (utilisation, memory), every GPU process
(ours / not ours / not visible from here), 1-min load vs CPU count, the busiest processes over a
short window (ours / not ours, user, command), memory, disks, and a list of contention reasons
(empty = nothing seen). The watchdog writes the same snapshot automatically at each step start
and end (chain dir snapshots/, plus a copy in the step's snapshot_dir if the plan sets one).

Only reads the machine; the only file it writes is --out.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import probe as P           # noqa: E402


def take(cfg, homes=(), tag=None):
    homes = list(homes) or [os.path.expanduser(cfg["watch_home"])]
    snap = P.host_snapshot(homes, list(cfg["disks"]), cfg["gpu"]["backend"], cfg["gpu"].get("fake_file"),
                           cfg.get("own_users") or (), float(cfg["watchdog"]["cpu_sample_s"]))
    pc = cfg["patrol"]
    why = P.contention(snap, pc["other_gpu_mem_mb"], pc["other_cpu_pct"], pc["load_per_cpu"])
    snap.update({"ts": C.iso(snap["now"], cfg), "exp_id": tag, "contention": [{"kind": k, **v} for k, v in why]})
    return snap


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-snapshot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag")
    ap.add_argument("--home", action="append", default=[])
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    snap = take(cfg, a.home, a.tag)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    print("%s · contention: %s" % (a.out, ", ".join(c["kind"] for c in snap["contention"]) or "none seen"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
