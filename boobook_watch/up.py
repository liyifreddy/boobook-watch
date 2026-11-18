#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Start a chain on a machine AND register it as expected, in one command (run on your own computer).

  boobook-up [--config C] HOST PLAN.json

1. append one row to the expect file FIRST (plan end resolved to an absolute time with offset), so that if
   anything below fails the patrol still reports "should be running but is not". A plan that is refused
   (no owner, no first episode, a step missing name / cmd / done, a relative done path) also gets one row,
   note "起链被拒：<why>", so the board shows why nothing is running; the row of a chain that later does
   start is corrected in place ("… 起了（此前被拒，已更正）"). The done flag's directory is NOT looked at
   here — these paths belong to the other machine; that check runs there, in `start`;
2. copy the boobook_watch package, the plan and a machine config to HOST:<up.code_dir> (scp -r, through your
   ssh config). The machine config holds only what the watchdog reads (time zone, watch_home, disks,
   watchdog switches such as legacy_state_words, GPU backend); patrol commands, relay settings and
   notify secrets stay on your computer unless up.send_notify is true;
3. `boobook-box --config <that file> start` there: it returns 0 only after the watchdog has registered.
With intake.require_intake on (or for the intake plan boobook-intake makes) the order is copy -> ask the card
whether this plan may start (`boobook_watch.intake check`) -> register -> start; a refusal there starts
nothing and, like every other refusal, leaves one "起链被拒：<why>" row in the expect file.
If the chain already has a row in the expect file, no row is added. Pushes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import first_episode as FE  # noqa: E402
from . import intake as IN         # noqa: E402
from . import patrol as PT         # noqa: E402
from . import watchdog as W        # noqa: E402


def add_expect(cfg, host, chain, home, plan_end, owner, note):
    """One row in the expect file (what the patrol compares against), unless this host+chain already has one.
    -> "added" | "exists". A tab or newline in the note would break the table: both become a space."""
    path = cfg["patrol"]["expect_file"]
    rows = PT.read_expect(path, cfg)
    if any(x["host"] == host and x["chain"] == chain for x in rows):
        return "exists"
    vals = {"host": host, "chain": chain, "home": home, "plan_end": plan_end or "",
            "owner": owner or "", "note": " ".join(str(note or "").split())}
    cols = cfg["patrol"]["expect_columns"]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("\t".join(str(vals.get(c, "")).replace("\t", " ") for c in cols) + "\n")
    return "added"


def update_expect(cfg, host, chain, **vals):
    """Rewrite the ONE existing row of (host, chain), leaving every other line exactly as it was. Used to
    correct a row: a chain first refused and then started must not stay on the board as refused, and a new
    plan_end / owner must not stay stale. -> "updated" | "missing"."""
    path = cfg["patrol"]["expect_file"]
    cols = list(cfg["patrol"]["expect_columns"])
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return "missing"
    out, done = [], False
    for ln in lines:
        s = ln.rstrip("\n")
        if not s.strip() or s.lstrip().startswith("#"):
            out.append(ln)
            continue
        v = [x.strip() for x in s.split("\t")]
        low = [x.lower() for x in v]
        if ("chain" in low) and ("host" in low or "box" in low):     # header row: it defines the order
            cols = ["host" if x == "box" else x for x in low]
            out.append(ln)
            continue
        if low[0] in ("host", "box"):
            out.append(ln)
            continue
        v += [""] * (len(cols) - len(v))
        row = dict(zip(cols, v))
        if not done and row.get("host") == host and row.get("chain") == chain:
            row.update({k: str(x) for k, x in vals.items()})
            out.append("\t".join(str(row.get(c, "")).replace("\t", " ") for c in cols) + "\n")
            done = True
        else:
            out.append(ln)
    if not done:
        return "missing"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out)
    os.replace(tmp, path)
    return "updated"


def refuse(cfg, host, chain, why, home=""):
    """A refused chain must still be visible on the board: one expect row that says why it was refused
    (otherwise the only sign is an empty card, and nobody knows a chain was meant to run). The row of a
    chain that already has one is rewritten with the newest reason instead of piling up rows."""
    print("⛔ %s: %s" % (chain, why), file=sys.stderr)
    try:
        state = add_expect(cfg, host, chain, home, "", "", "起链被拒：" + why)
        if state == "exists":
            state = update_expect(cfg, host, chain, note="起链被拒：" + why)
    except OSError as e:
        print("   also could not write the expect row (%s)" % e, file=sys.stderr)
        return 2
    if state in ("added", "updated"):
        print("   expect: %s %s records the reason (起链被拒)" % (host, chain), file=sys.stderr)
    else:
        print("   expect: %s %s could not be registered" % (host, chain), file=sys.stderr)
    return 2


def remote_dir(path):
    """Shell form of a remote directory: '~/x' becomes "$HOME"/'x' so the remote shell expands it (a quoted ~ is not)."""
    if path in ("~", "~/"):
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def scp_dir(path):
    """scp form: a remote path without a leading '/' is relative to the remote home."""
    if path in ("~", "~/"):
        return "."
    return path[2:] if path.startswith("~/") else path


def _paths(chain):
    return "plans/%s.json" % chain, "plans/%s.config.json" % chain


def copy(a, cfg, plan, runner):
    chain = plan["chain"]
    code = cfg["up"]["code_dir"]
    ssh = list(cfg["patrol"]["ssh"])
    scp = ["scp", "-q"] + [x for x in ssh[1:]]      # same -o options as ssh
    pkg = os.path.dirname(os.path.abspath(__file__))
    rcfg = C.remote_config(cfg, plan)
    plan_rel, cfg_rel = _paths(chain)
    try:
        with tempfile.TemporaryDirectory(prefix="boobook_up_") as td:
            cfg_local = os.path.join(td, chain + ".config.json")
            with open(cfg_local, "w", encoding="utf-8") as f:
                json.dump(rcfg, f, ensure_ascii=False, indent=1)
            runner(ssh + [a.host, "mkdir -p %s/plans" % remote_dir(code)], check=True)
            runner(scp + ["-r", pkg, "%s:%s/" % (a.host, scp_dir(code))], check=True)
            runner(scp + [a.plan, "%s:%s/%s" % (a.host, scp_dir(code), plan_rel)], check=True)
            runner(scp + [cfg_local, "%s:%s/%s" % (a.host, scp_dir(code), cfg_rel)], check=True)
    except (subprocess.CalledProcessError, OSError) as e:
        print("⛔ copying to %s failed (%s); the expect row stays, so the patrol will report the chain as missing" % (a.host, e),
              file=sys.stderr)
        return 2
    return 0


def copy_and_check(a, cfg, plan, runner):
    """require_intake / intake plan: copy first, then ask the card whether this plan may start (nothing registered yet)."""
    chain = plan["chain"]
    if copy(a, cfg, plan, runner):
        return 2
    plan_rel, cfg_rel = _paths(chain)
    q = shlex.quote
    r = runner(list(cfg["patrol"]["ssh"]) + [a.host, "cd %s && %s -m boobook_watch.intake --config %s check %s" % (
        remote_dir(cfg["up"]["code_dir"]), cfg["patrol"]["remote_python"], q(cfg_rel), q(plan_rel))],
        capture_output=True, text=True)
    if r.returncode != 0:
        said = ((r.stdout or "") + (r.stderr or "")).strip()
        if said:
            print(said, file=sys.stderr)
        last = said.splitlines()[-1].lstrip("⛔ ").strip() if said else "rc %s" % r.returncode
        return refuse(cfg, a.host, chain, "intake admission refused on %s: %s; nothing started" % (a.host, last),
                      plan.get("watch_home") or cfg["watch_home"])
    return 0


def start(a, cfg, plan, runner):
    chain = plan["chain"]
    code = cfg["up"]["code_dir"]
    ssh = list(cfg["patrol"]["ssh"])
    q = shlex.quote
    plan_rel, cfg_rel = _paths(chain)
    r = runner(ssh + [a.host, "cd %s && %s -m boobook_watch.watchdog --config %s start %s" % (
        remote_dir(code), cfg["patrol"]["remote_python"], q(cfg_rel), q(plan_rel))], capture_output=True, text=True)
    print(r.stdout, end="")
    if r.returncode != 0 or r.stdout.lstrip().startswith("⛔"):
        print(r.stderr, end="", file=sys.stderr)
        print("⛔ start on %s failed (rc %s); the expect row stays, so the patrol will report the chain as missing"
              % (a.host, r.returncode), file=sys.stderr)
        return 2
    return 0


def main(argv=None, runner=subprocess.run):
    ap = argparse.ArgumentParser(prog="boobook-up", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("host")
    ap.add_argument("plan")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    with open(a.plan, encoding="utf-8") as f:
        plan = json.load(f)
    chain = plan.get("chain") or ""
    if not chain:
        print("⛔ the plan has no chain name", file=sys.stderr)
        return 2
    home = plan.get("watch_home") or cfg["watch_home"]
    if not C.zone_name(cfg):
        return refuse(cfg, a.host, chain, "display_tz is empty and this computer's IANA zone cannot be determined; "
                      "set display_tz (boobook-init) so every machine shows the same times", home)
    why = W.steps_preflight(plan, cfg) or FE.rule(plan, cfg)[1]
    if why:                         # before anything is written or sent, but the board still learns of it
        return refuse(cfg, a.host, chain, why, home)
    if not (plan.get("owner") or "").strip():
        return refuse(cfg, a.host, chain, "the plan has no owner. The board says who to wake by this field; a chain "
                      "without one is a chain nobody is told about when it fails. Add \"owner\": \"<session name>\".",
                      home)
    try:
        plan_end = C.absolute_time(plan.get("plan_end"), dict(cfg, display_tz=C.zone_name(cfg)))
    except ValueError as e:
        return refuse(cfg, a.host, chain, "plan_end: %s" % e, home)
    if IN.is_intake(plan):          # only the plan boobook-intake makes for this protocol
        why = IN.check_intake_plan(plan, cfg)
        if why:
            return refuse(cfg, a.host, chain, why, home)
    early = IN.required(cfg) or IN.is_intake(plan)
    if early:
        # admission is checked on the card before the chain is registered anywhere: copy, check, then expect + start
        r = copy_and_check(a, cfg, plan, runner)
        if r:
            return r

    # 1. register as expected before anything can fail
    note = "boobook-up " + C.hm(time.time(), cfg)
    if add_expect(cfg, a.host, chain, home, plan_end, plan.get("owner") or "", note) == "added":
        print("expect: added %s %s (plan end %s)" % (a.host, chain, plan_end or "-"))

    # 2. copy package, plan and the machine config
    if not early:
        r = copy(a, cfg, plan, runner)
        if r:
            return r

    # 3. start there, with that config
    if start(a, cfg, plan, runner):
        return 2
    # the chain is running: a row left by an earlier refusal (or an older plan_end / owner) is corrected here
    row = next((x for x in PT.read_expect(cfg["patrol"]["expect_file"], cfg)
                if x["host"] == a.host and x["chain"] == chain), None)
    fresh = "boobook-up " + C.hm(time.time(), cfg) + " 起了"
    if row is None:
        add_expect(cfg, a.host, chain, home, plan_end, plan.get("owner") or "", fresh)
    elif str(row.get("note") or "").startswith("起链被拒"):
        update_expect(cfg, a.host, chain, home=home, plan_end=plan_end, owner=plan.get("owner") or "",
                      note=fresh + "（此前被拒，已更正）")
        print("expect: %s %s 的「起链被拒」一行更正为已起" % (a.host, chain))
    else:                           # a normal row: refresh only what went stale (plan_end / owner / home), keep its note
        upd = {k: v for k, v in (("home", home), ("plan_end", plan_end), ("owner", plan.get("owner") or ""))
               if str(row.get(k) or "") != str(v or "")}
        if upd:
            update_expect(cfg, a.host, chain, **upd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
