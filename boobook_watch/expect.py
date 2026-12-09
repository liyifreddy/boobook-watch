#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The expect file over time: which rows are finished, and `boobook expect prune` to clear them.

A row of the expect file says "this chain should be running". Once the chain has ended it should not:
  * the patrol never reports an ended chain as "should be running" (ALL_DONE / CHAIN_FAIL / STOPPED on the
    machine, or a note that starts with one of the markers below);
  * with patrol.mark_ended on (default off) the patrol also writes the ending into the row's note, so the file
    itself says [done] / [failed] / [stopped] without anyone editing it;
  * `boobook expect prune [--dry-run] [--yes]` lists the finished rows (marked notes, refused rows, and chains the
    last patrol saw ended) and, after a yes, copies the file to <file>.bak-<time> and removes exactly those lines.

  boobook expect [--config C] list
  boobook expect [--config C] prune [--dry-run] [--yes]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from .i18n import t                # noqa: E402

DONE, FAILED, STOPPED, REFUSED = "[done]", "[failed]", "[stopped]", "[refused]"
ENDED_MARKERS = (DONE, FAILED, STOPPED, REFUSED)
ENDED_STATES = ("done", "done_with_failures", "stopped")


def note_marker(note):
    n = str(note or "")
    for m in ENDED_MARKERS:
        if n.startswith(m):
            return m
    if n.startswith("起链被拒"):     # v1 refused rows
        return REFUSED
    return None


def chain_ending(c):
    """A probed chain record -> DONE / FAILED / STOPPED, or None while it has not ended."""
    flags = set(c.get("flags") or [])
    st = (c.get("status") or {}).get("state_code") or (c.get("status") or {}).get("state")
    if "CHAIN_FAIL" in flags or st == "done_with_failures":
        return FAILED
    if "STOPPED" in flags:          # a "stopped" state without the flag is not trusted (stopped_by_hand needs the flag)
        return STOPPED
    if "ALL_DONE" in flags or st == "done":
        return DONE
    return None


def endings(data):
    """Probe data of one host -> {chain: marker} of the chains that have ended there."""
    out = {}
    for c in (data or {}).get("chains", []) or []:
        name = (c.get("status") or {}).get("chain")
        m = chain_ending(c) if name else None
        if m:
            out[name] = m
    return out


def mark_ended(cfg, probes):
    """patrol.mark_ended: write the ending into the note of each still-unmarked row. -> [(host, chain, marker)]."""
    from . import up as U
    from . import patrol as PT
    path = cfg["patrol"]["expect_file"]
    done = []
    rows = PT.read_expect(path, cfg)
    for host, data, *_ in probes:
        ends = endings(data)
        for r in rows:
            if r["host"] != host or note_marker(r.get("note")) or r["chain"] not in ends:
                continue
            m = ends[r["chain"]]
            note = "%s %s" % (m, t(cfg, "exp_ended_" + m.strip("[]"), when=C.hm(time.time(), cfg)))
            old = str(r.get("note") or "").strip()
            if old:
                note += " | " + old
            if U.update_expect(cfg, host, r["chain"], note=note) == "updated":
                done.append((host, r["chain"], m))
    return done


def last_endings(cfg):
    """{(host, chain): marker} from the last patrol round (patrol_out/last.json), if there is one."""
    p = os.path.join(cfg["patrol"]["out_dir"], "last.json")
    try:
        with open(p, encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for host, data in (rec.get("raw") or {}).items():
        for ch, m in endings(data).items():
            out[(host, ch)] = m
    return out


def finished(cfg):
    """-> [(row, why)] of the rows that no longer mean "should be running"."""
    from . import patrol as PT
    seen = last_endings(cfg)
    out = []
    for r in PT.read_expect(cfg["patrol"]["expect_file"], cfg):
        m = note_marker(r.get("note")) or seen.get((r["host"], r["chain"]))
        if m:
            out.append((r, m))
    return out


def _row_key(line, cols):
    v = [x.strip() for x in line.rstrip("\n").split("\t")]
    v += [""] * (len(cols) - len(v))
    d = dict(zip(cols, v))
    return d.get("host"), d.get("chain")


def prune(cfg, keys):
    """Remove the data lines of (host, chain) in keys, keep every other line (comments, header) as it was.
    A copy goes to <file>.bak-<YYYYmmdd-HHMMSS> first. -> (backup path, removed count)."""
    path = cfg["patrol"]["expect_file"]
    cols = list(cfg["patrol"]["expect_columns"])
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    bak = "%s.bak-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(path, bak)
    out, n = [], 0
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#"):
            out.append(ln)
            continue
        low = [x.strip().lower() for x in ln.rstrip("\n").split("\t")]
        if ("chain" in low) and ("host" in low or "box" in low):
            cols = ["host" if x == "box" else x for x in low]
            out.append(ln)
            continue
        if low[0] in ("host", "box"):
            out.append(ln)
            continue
        if _row_key(ln, cols) in keys:
            n += 1
            continue
        out.append(ln)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out)
    os.replace(tmp, path)
    return bak, n


def main(argv=None, ask=None):
    ap = argparse.ArgumentParser(prog="boobook expect", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("list")
    x = sp.add_parser("prune")
    x.add_argument("--dry-run", action="store_true", help="only list what would be removed")
    x.add_argument("--yes", action="store_true", help="do not ask")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    T = lambda k, **kw: t(cfg, k, **kw)   # noqa: E731
    path = cfg["patrol"]["expect_file"]
    if not os.path.exists(path):
        print(T("exp_no_file", path=path), file=sys.stderr)
        return 1
    fin = finished(cfg)
    if a.cmd == "list":
        from . import patrol as PT
        ends = {(r["host"], r["chain"]): m for r, m in fin}
        for r in PT.read_expect(path, cfg):
            m = ends.get((r["host"], r["chain"]))
            print("%s\t%s\t%s\t%s" % (m or T("exp_should_run"), r["host"], r["chain"], r.get("note") or ""))
        return 0
    if not fin:
        print(T("exp_prune_none", path=path))
        return 0
    print(T("exp_prune_head", n=len(fin), path=path))
    for r, m in fin:
        print("  %s\t%s\t%s" % (m, r["host"], r["chain"]))
    if a.dry_run:
        print(T("exp_prune_dry"))
        return 0
    if not a.yes:
        if ask is None:
            if not sys.stdin.isatty():
                print(T("exp_prune_need_yes"), file=sys.stderr)
                return 2
            ask = input
        if ask(T("exp_prune_ask")).strip().lower() not in ("y", "yes", "j", "ja", "是"):
            print(T("exp_prune_kept"))
            return 1
    bak, n = prune(cfg, {(r["host"], r["chain"]) for r, _ in fin})
    print(T("exp_prune_done", n=n, bak=bak))
    return 0


if __name__ == "__main__":
    sys.exit(main())
