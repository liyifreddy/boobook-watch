#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Board (layer 4): one page a human reads in a minute. ⛔ act now / ⚠️ look / ✅ the rest; at most max_lines.

The patrol writes board.md every round. This entry point re-renders boards from stored rounds,
e.g. the history a relay machine collected overnight:

  boobook-board [--config C] FILE                  last round in FILE (last.json or a history .jsonl)
  boobook-board [--config C] FILE --at 03:30       the round closest to that time
  boobook-board [--config C] FILE --timeline       one line per round: time · exit code · ⛔ · ⚠️ · unreachable hosts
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
from .i18n import t                # noqa: E402


def render(rec, cfg, full_path="last.json"):
    T = lambda k, **kw: t(cfg, k, **kw)   # noqa: E731
    stop, warn = rec.get("stop", []), rec.get("warn", [])
    head = [T("board_title"), "",
            T("board_head", now=C.hm(rec.get("epoch"), cfg), n=len(rec.get("hosts", [])), secs=rec.get("secs", 0),
              ns=len(stop), nw=len(warn)), ""]
    body = [T("sec_stop") if stop else T("sec_stop_none")] + ["- " + x for x in stop] + [""]
    body += [T("sec_warn") if warn else T("sec_warn_none")] + ["- " + x for x in warn] + [""]
    if rec.get("acks"):
        body += [T("ack_hint", list=", ".join(rec["acks"])), ""]
    body.append(T("sec_hosts"))
    for p in rec.get("paras", []):
        body += p + [""]
    # hosts nobody looked at this round: named on top, never cut by truncation
    pin = []
    down = [h for h, v in (rec.get("raw") or {}).items() if isinstance(v, dict) and v.get("err")]
    if down:
        pin.append(T("pin_unreachable", hosts=", ".join(down)))
    if rec.get("not_patrolled"):
        pin.append(T("pin_not_patrolled", hosts=", ".join(rec["not_patrolled"])))
    if pin:
        head += pin + [""]
    lines = head + body
    n = int(cfg["patrol"]["max_lines"])
    if len(lines) > n:
        lines = head + body[:max(0, n - len(head) - 1)] + [T("truncated", n=n, path=full_path)]
    return lines


def load_rounds(path):
    with open(path, encoding="utf-8") as f:
        if path.endswith(".jsonl"):
            return [json.loads(ln) for ln in f if ln.strip()]
        return [json.load(f)]


def pick(rounds, at, cfg):
    if not at:
        return rounds[-1]
    target = C.parse_time(at, cfg, rounds[-1]["epoch"])
    if target and target > rounds[-1]["epoch"] + 6 * 3600:   # 'HH:MM' read as tomorrow; we want the past
        target -= 86400
    return min(rounds, key=lambda r: abs(r["epoch"] - (target or 0)))


def timeline(rounds, cfg):
    out = []
    for r in rounds:
        down = [h for h, v in (r.get("raw") or {}).items() if isinstance(v, dict) and v.get("err")]
        out.append("%s · rc %s · ⛔ %d · ⚠️ %d%s" % (C.hm(r["epoch"], cfg), r.get("rc"), len(r.get("stop", [])),
                                                   len(r.get("warn", [])), (" · down: " + ", ".join(down)) if down else ""))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-board", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("file")
    ap.add_argument("--at")
    ap.add_argument("--timeline", action="store_true")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    rounds = load_rounds(a.file)
    if not rounds:
        print("no rounds in %s" % a.file)
        return 1
    if a.timeline:
        print("\n".join(timeline(rounds, cfg)))
        return 0
    r = pick(rounds, a.at, cfg)
    print("\n".join(render(r, cfg, a.file)))
    return r.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main())
