#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Start a chain on a machine AND register it as expected, in one command (run on your own computer).

  boobook-up [--config C] HOST PLAN.json

1. append one row to the expect file FIRST (plan end resolved to an absolute time with offset), so that if
   anything below fails the patrol still reports "should be running but is not". A plan that is refused
   (no owner, no first episode, a step missing name / cmd / done, a relative done path) also gets one row,
   note "[refused] <why>", so the board shows why nothing is running; the row of a chain that later does
   start is corrected in place ("[started] … (refused before, corrected)"). The bracketed marker is what
   the code reads; the words after it come from i18n. The done flag's directory is NOT looked at
   here — these paths belong to the other machine; that check runs there, in `start`;
2. copy the boobook_watch package, the plan and a machine config to HOST:<up.code_dir> (scp -r, through your
   ssh config). The machine config holds only what the watchdog reads (time zone, watch_home, disks,
   watchdog switches such as legacy_state_words, GPU backend); patrol commands, relay settings and
   notify secrets stay on your computer unless up.send_notify is true;
3. `boobook-box --config <that file> start` there: it returns 0 only after the watchdog has registered.
With intake.require_intake on (or for the intake plan boobook-intake makes) the order is copy -> ask the card
whether this plan may start (`boobook_watch.intake check`) -> register -> start; a refusal there starts
nothing and, like every other refusal, leaves one "[refused] <why>" row in the expect file.
HOST "local" (or any name in patrol.local_hosts) means this computer: no ssh, no copy of the package; the plan
and the machine config are still written to <up.code_dir>/plans/ so both modes leave the same files.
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
from .i18n import t                # noqa: E402

REFUSED, STARTED, STOPPED = "[refused]", "[started]", "[stopped]"   # machine-read markers at the start of an expect note


def is_refused_note(note):
    """A row written by refuse(). The old v1 rows started with the Chinese words; they are still recognised."""
    n = str(note or "")
    return n.startswith(REFUSED) or n.startswith("\u8d77\u94fe\u88ab\u62d2")


def is_local(cfg, host):
    return host in (cfg["patrol"].get("local_hosts") or ["local"])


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
        if not done and (host is None or row.get("host") == host) and row.get("chain") == chain:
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
    note = REFUSED + " " + t(cfg, "exp_refused", why=why)
    try:
        state = add_expect(cfg, host, chain, home, "", "", note)
        if state == "exists":
            state = update_expect(cfg, host, chain, note=note)
    except OSError as e:
        print(t(cfg, "up_expect_write_fail", err=e), file=sys.stderr)
        return 2
    if state in ("added", "updated"):
        print(t(cfg, "up_expect_refused", host=host, chain=chain), file=sys.stderr)
    else:
        print(t(cfg, "up_expect_unregistered", host=host, chain=chain), file=sys.stderr)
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


def copy_local(a, cfg, plan):
    """local: nothing to send; plan and machine config go to <code_dir>/plans/ like on a remote machine."""
    code = os.path.expanduser(cfg["up"]["code_dir"])
    plan_rel, cfg_rel = _paths(plan["chain"])
    try:
        os.makedirs(os.path.join(code, "plans"), exist_ok=True)
        with open(os.path.join(code, cfg_rel), "w", encoding="utf-8") as f:
            rcfg = C.remote_config(cfg, plan)
            # the patrol and the expect file call this computer by the alias it was started with ("local"),
            # so the watchdog uses that name too unless the user set config "host" or the plan names one
            rcfg.setdefault("host", cfg.get("host") or a.host)
            json.dump(rcfg, f, ensure_ascii=False, indent=1)
        with open(a.plan, encoding="utf-8") as src, open(os.path.join(code, plan_rel), "w", encoding="utf-8") as f:
            f.write(src.read())
    except OSError as e:
        print(t(cfg, "up_copy_fail", host=a.host, err=e), file=sys.stderr)
        return 2
    return 0


def host_cmd(cfg, host, module, args):
    """-> (argv, kwargs) that run `python -m boobook_watch.<module> args...` inside up.code_dir on HOST."""
    code = cfg["up"]["code_dir"]
    if is_local(cfg, host):
        pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, PYTHONPATH=pkg_parent + os.pathsep + os.environ.get("PYTHONPATH", ""))
        return [sys.executable, "-m", "boobook_watch." + module] + list(args), {"cwd": os.path.expanduser(code), "env": env}
    q = shlex.quote
    return list(cfg["patrol"]["ssh"]) + [host, "cd %s && %s -m boobook_watch.%s %s" % (
        remote_dir(code), cfg["patrol"]["remote_python"], module, " ".join(q(x) for x in args))], {}


def ssh_timeout(cfg):
    return float((cfg.get("up") or {}).get("ssh_timeout_s") or 180)


def ssh_hint(cfg, host, err):
    """One line when ssh hung or the server refused a session (sshd MaxSessions full, a stuck ControlMaster)."""
    s = str(err) + " " + str(getattr(err, "stderr", "") or "")
    if isinstance(err, subprocess.TimeoutExpired) or "session open refused" in s.lower() or "timed out" in s.lower():
        print(t(cfg, "up_ssh_hint", host=host, s=int(ssh_timeout(cfg))), file=sys.stderr)


def copy(a, cfg, plan, runner, registered=True):
    if is_local(cfg, a.host):
        return copy_local(a, cfg, plan)
    chain = plan["chain"]
    code = cfg["up"]["code_dir"]
    ssh = list(cfg["patrol"]["ssh"])
    scp = ["scp", "-q"] + [x for x in ssh[1:]]      # same -o options as ssh
    pkg = os.path.dirname(os.path.abspath(__file__))
    rcfg = C.remote_config(cfg, plan)
    # events on the machine use the alias the patrol and the expect file use (not the card's own hostname),
    # unless the plan names one; the watchdog adds the hostname to each event as a second field
    rcfg["host"] = a.host
    plan_rel, cfg_rel = _paths(chain)
    try:
        with tempfile.TemporaryDirectory(prefix="boobook_up_") as td:
            cfg_local = os.path.join(td, chain + ".config.json")
            with open(cfg_local, "w", encoding="utf-8") as f:
                json.dump(rcfg, f, ensure_ascii=False, indent=1)
            to = ssh_timeout(cfg)
            runner(ssh + [a.host, "mkdir -p %s/plans" % remote_dir(code)], check=True, timeout=to)
            runner(scp + ["-r", pkg, "%s:%s/" % (a.host, scp_dir(code))], check=True, timeout=to)
            runner(scp + [a.plan, "%s:%s/%s" % (a.host, scp_dir(code), plan_rel)], check=True, timeout=to)
            runner(scp + [cfg_local, "%s:%s/%s" % (a.host, scp_dir(code), cfg_rel)], check=True, timeout=to)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
        ssh_hint(cfg, a.host, e)
        if not registered:          # the early path registers nothing before this: the refusal is the row
            return refuse(cfg, a.host, chain, "copying to %s failed (%s); nothing started" % (a.host, e),
                          plan.get("watch_home") or cfg["watch_home"])
        print(t(cfg, "up_copy_fail", host=a.host, err=e), file=sys.stderr)
        return 2
    return 0


def copy_and_check(a, cfg, plan, runner):
    """require_intake / intake plan: copy first, then ask the card whether this plan may start (nothing registered yet)."""
    chain = plan["chain"]
    if copy(a, cfg, plan, runner, registered=False):
        return 2
    plan_rel, cfg_rel = _paths(chain)
    argv, kw = host_cmd(cfg, a.host, "intake", ["--config", cfg_rel, "check", plan_rel])
    try:
        r = runner(argv, capture_output=True, text=True, timeout=ssh_timeout(cfg), **kw)
    except subprocess.TimeoutExpired as e:
        ssh_hint(cfg, a.host, e)
        return refuse(cfg, a.host, chain, "intake check on %s timed out; nothing started" % a.host,
                      plan.get("watch_home") or cfg["watch_home"])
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
    plan_rel, cfg_rel = _paths(chain)
    argv, kw = host_cmd(cfg, a.host, "watchdog", ["--config", cfg_rel, "start", plan_rel])
    try:
        r = runner(argv, capture_output=True, text=True, timeout=ssh_timeout(cfg), **kw)
    except subprocess.TimeoutExpired as e:
        ssh_hint(cfg, a.host, e)
        print(t(cfg, "up_start_fail", host=a.host, rc="timeout"), file=sys.stderr)
        return 2
    print(r.stdout, end="")
    if r.returncode != 0 or r.stdout.lstrip().startswith("⛔"):
        print(r.stderr, end="", file=sys.stderr)
        ssh_hint(cfg, a.host, r.stderr or "")
        print(t(cfg, "up_start_fail", host=a.host, rc=r.returncode), file=sys.stderr)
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
    if not (plan.get("owner") or "").strip() and (cfg.get("default_owner") or "").strip():
        plan["owner"] = cfg["default_owner"].strip()     # used for the expect row; the plan file itself is not changed
    if is_local(cfg, a.host) and not sys.platform.startswith("linux"):
        print(t(cfg, "up_local_linux_only", platform=sys.platform), file=sys.stderr)
        return 2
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
                      "without one is a chain nobody is told about when it fails. Add \"owner\": \"<your name>\" "
                      "(or default_owner in the config).",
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
    note = "boobook up " + C.hm(time.time(), cfg)
    if add_expect(cfg, a.host, chain, home, plan_end, plan.get("owner") or "", note) == "added":
        print(t(cfg, "up_expect_added", host=a.host, chain=chain, plan_end=plan_end or "-"))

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
    fresh = STARTED + " " + t(cfg, "exp_started", when=C.hm(time.time(), cfg))
    if row is None:
        add_expect(cfg, a.host, chain, home, plan_end, plan.get("owner") or "", fresh)
    elif str(row.get("note") or "").startswith(STOPPED):     # stopped by hand before, started again
        update_expect(cfg, a.host, chain, home=home, plan_end=plan_end, owner=plan.get("owner") or "", note=fresh)
    elif is_refused_note(row.get("note")):
        update_expect(cfg, a.host, chain, home=home, plan_end=plan_end, owner=plan.get("owner") or "",
                      note=fresh + " " + t(cfg, "exp_corrected"))
        print(t(cfg, "up_expect_corrected", host=a.host, chain=chain))
    else:                           # a normal row: refresh only what went stale (plan_end / owner / home), keep its note
        upd = {k: v for k, v in (("home", home), ("plan_end", plan_end), ("owner", plan.get("owner") or ""))
               if str(row.get(k) or "") != str(v or "")}
        if upd:
            update_expect(cfg, a.host, chain, **upd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
