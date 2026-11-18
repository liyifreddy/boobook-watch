#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Watch one long job that was started outside a chain, and resume it once if it dies.

  boobook-external [--config C] [--once] SPEC.json

Off by default (config "external": {"enabled": false}). SPEC.json:

  {"name": "collect_s3",                       // plain directory name
   "cmd": "bash /data/jobs/collect.sh s3 --resume",   // run again EXACTLY like this (it must resume, not restart)
   "cwd": "/data/jobs",
   "done": "/data/out/s3.DONE",                 // the job writes it when finished; then this watcher exits 0
   "match": "collect.sh s3",                    // optional: how to recognise the job in a process list (default: cmd)
   "log": "/data/out/s3.resume.log"}            // optional: where the resumed run writes

Every tick_s: done flag there -> exit 0. A process whose command line contains `match` (or that carries
BOOBOOK_EXTERNAL=<name>, which a resumed run gets) alive -> fine. Neither, on two ticks in a row -> dead:
the first time it is started again with the same cmd and cwd (⚠️); when it dies again (retries used up) a ⛔
is written and the watcher exits 1. It never kills anything. State and events: <state_dir>/<name>/.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import notify as N          # noqa: E402
from . import probe as P           # noqa: E402
from .i18n import t                # noqa: E402


def find(match, name):
    """-> pids whose command line contains match, or that carry BOOBOOK_EXTERNAL=name (never this process)."""
    me, out = {os.getpid(), os.getppid()}, []
    tag = ("BOOBOOK_EXTERNAL=%s" % name).encode()
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for d in names:
        if not d.isdigit() or int(d) in me:
            continue
        pid = int(d)
        st = P.proc_stat(pid)
        if not st or st[0] in ("X", "Z"):
            continue
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                cl = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "boobook-external" in cl or "boobook_watch.external" in cl:
            continue
        if match and match in cl:
            out.append(pid)
            continue
        if st[0] != "D":
            try:
                with open("/proc/%d/environ" % pid, "rb") as f:
                    if tag in f.read().split(b"\0"):
                        out.append(pid)
            except OSError:
                pass
    return out


class External:
    def __init__(self, spec, cfg):
        self.cfg = cfg
        self.spec = spec
        for k in ("name", "cmd", "done"):
            if not spec.get(k):
                raise SystemExit(t(cfg, "ext_spec_missing", key=k))
        if not re.fullmatch(r"[A-Za-z0-9_.\-\u4e00-\u9fff]+", spec["name"]):
            raise SystemExit(t(cfg, "ext_spec_missing", key="name"))
        self.name = spec["name"]
        self.done = os.path.expanduser(spec["done"])
        self.match = spec.get("match") or spec["cmd"]
        self.home = os.path.join(os.path.expanduser(cfg["external"].get("state_dir") or "~/boobook/external"), self.name)
        os.makedirs(self.home, exist_ok=True)
        self.limit = int(spec.get("retries", cfg["external"].get("retries", 1)))
        self.resumed = 0
        self.missing = 0
        self.sinks = N.make_sinks(cfg)
        self.state = "watching"

    def event(self, level, kind, what):
        ev = {"ts": C.iso(time.time(), self.cfg), "epoch": int(time.time()), "level": level, "kind": kind,
              "box": P.hostname(), "chain": "external:" + self.name, "what": what}
        line = "%s\t%s\n" % (ev["ts"], json.dumps(ev, ensure_ascii=False))
        print(line, end="", flush=True)
        with open(os.path.join(self.home, "events.log"), "a", encoding="utf-8") as f:
            f.write(line)
        for s in self.sinks:
            try:
                if s.wants(ev):
                    s.send(ev)
            except Exception:
                pass
        self.write_status()

    def write_status(self):
        st = {"name": self.name, "state": self.state, "resumed": self.resumed, "retries": self.limit,
              "cmd": self.spec["cmd"], "done": self.done, "heartbeat_epoch": int(time.time())}
        tmp = os.path.join(self.home, "status.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(self.home, "status.json"))

    def resume(self):
        log = os.path.expanduser(self.spec.get("log") or os.path.join(self.home, "resume.log"))
        os.makedirs(os.path.dirname(log) or ".", exist_ok=True)
        env = dict(os.environ, BOOBOOK_EXTERNAL=self.name)
        with open(log, "a") as lf:
            p = subprocess.Popen(["bash", "-c", self.spec["cmd"]], stdout=lf, stderr=subprocess.STDOUT,
                                 cwd=self.spec.get("cwd") or None, env=env, start_new_session=True)
        return p

    def tick(self):
        """-> 'done' | 'alive' | 'resumed' | 'gave_up' | 'missing'."""
        if os.path.exists(self.done):
            self.state = "done"
            self.event("ℹ️", "ext_done", t(self.cfg, "ext_done", name=self.name, flag=self.done))
            return "done"
        if find(self.match, self.name):
            self.missing = 0
            self.write_status()
            return "alive"
        self.missing += 1
        if self.missing < 2:              # one more look before calling it dead (a job between two of its processes)
            return "missing"
        self.missing = 0
        if self.resumed >= self.limit:
            self.state = "gave_up"
            self.event("⛔", "ext_gave_up", t(self.cfg, "ext_gave_up", name=self.name, n=self.resumed, flag=self.done))
            return "gave_up"
        self.resumed += 1
        p = self.resume()
        self.state = "resumed"
        self.event("⚠️", "ext_resumed", t(self.cfg, "ext_resumed", name=self.name, pid=p.pid, n=self.resumed,
                                          lim=self.limit, cmd=self.spec["cmd"][:80]))
        return "resumed"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-external", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--once", action="store_true", help="one tick, then exit")
    ap.add_argument("spec")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    if not cfg["external"].get("enabled"):
        print(t(cfg, "ext_off"))
        return 2
    with open(a.spec, encoding="utf-8") as f:
        x = External(json.load(f), cfg)
    x.event("ℹ️", "ext_start", t(cfg, "ext_start", name=x.name, match=x.match[:80], flag=x.done, lim=x.limit))
    while True:
        r = x.tick()
        if r == "done":
            return 0
        if r == "gave_up":
            return 1
        if a.once:
            return 0
        time.sleep(float(cfg["external"].get("tick_s") or 60))


if __name__ == "__main__":
    sys.exit(main())
