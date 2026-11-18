#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Marker-driven release: stop a rented machine once its owner has said "everything is saved".

  boobook-release [--config C] [--once] [--dry-run]

Off by default (config "release": {"enabled": false}). Runs on the machine. Every interval_s it looks at
the configured marker files (e.g. RELEASE_READY). A marker counts only when no file in its directory is
newer than the marker itself: "nothing was written after the owner said it was safe". Then:

  * verify_cmd (optional) must exit 0: check that this is the instance you mean to stop
    (e.g. compare the instance id the provider reports with the one in the container's environment);
  * cmd runs: the provider's STOP command. Never put a destroy / delete / terminate command here.

No cmd configured: the marker is only written down as "waiting for release" (nobody is stopped).
After a successful cmd the loop writes RELEASED next to the marker and exits 0. Every decision is one line
in the release log. The commands get BOOBOOK_MARKER in their environment.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from .i18n import t                # noqa: E402

DESTROY_WORDS = ("destroy", "delete", "terminate", "rm -")


def newer_than(marker, budget=20000):
    """-> path of a file in the marker's directory tree written after the marker, or None."""
    try:
        m = os.path.getmtime(marker)
    except OSError:
        return None
    top = os.path.dirname(os.path.abspath(marker))
    n = 0
    for root, _dirs, files in os.walk(top):
        for f in files:
            p = os.path.join(root, f)
            n += 1
            if n > budget:
                return None
            if os.path.abspath(p) == os.path.abspath(marker) or f == "RELEASED":
                continue
            try:
                if os.path.getmtime(p) > m:
                    return p
            except OSError:
                pass
    return None


def run_cmd(cmd, marker, timeout=300):
    env = dict(os.environ, BOOBOOK_MARKER=marker)
    try:
        r = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()[-200:]
    except Exception as e:
        return None, repr(e)


class Release:
    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.rc = cfg["release"]
        self.dry = dry_run
        self.log_path = os.path.expanduser(self.rc.get("log") or "~/boobook/release.log")
        self.last = None

    def say(self, key, **kw):
        line = "%s %s" % (C.iso(time.time(), self.cfg), t(self.cfg, key, **kw))
        print(line, flush=True)
        try:
            os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def say_once(self, key, **kw):
        """The same waiting line is written once, not every round."""
        k = (key, tuple(sorted(kw.items())))
        if k != self.last:
            self.last = k
            self.say(key, **kw)

    def round(self):
        """-> 'released' | 'waiting' | 'none'."""
        cmd = self.rc.get("cmd")
        for mk in [os.path.expanduser(x) for x in self.rc.get("markers") or []]:
            if not os.path.exists(mk):
                continue
            later = newer_than(mk)
            if later:
                self.say_once("rel_newer", marker=mk, file=later)
                return "waiting"
            if not cmd:
                self.say_once("rel_no_cmd", marker=mk)
                return "waiting"
            if self.dry:
                self.say("rel_dry", marker=mk, cmd=cmd)
                return "waiting"
            v = self.rc.get("verify_cmd")
            if v:
                rc, out = run_cmd(v, mk)
                if rc != 0:
                    self.say("rel_verify_fail", marker=mk, rc=rc, out=out)
                    return "waiting"
            rc, out = run_cmd(cmd, mk)
            if rc == 0:
                self.say("rel_done", marker=mk, out=out)
                try:
                    with open(os.path.join(os.path.dirname(mk), "RELEASED"), "w") as f:
                        f.write(C.iso(time.time(), self.cfg) + "\n")
                except OSError:
                    pass
                return "released"
            self.say("rel_cmd_fail", marker=mk, rc=rc, out=out)
            return "waiting"
        return "none"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-release", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--once", action="store_true", help="one round, then exit")
    ap.add_argument("--dry-run", action="store_true", help="say what would be done; run nothing")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    if not cfg["release"].get("enabled"):
        print(t(cfg, "rel_off"))
        return 2
    cmd = (cfg["release"].get("cmd") or "").lower()
    if any(w in cmd for w in DESTROY_WORDS):
        print(t(cfg, "rel_destroy_refused", cmd=cfg["release"]["cmd"]))
        return 2
    r = Release(cfg, a.dry_run)
    r.say("rel_start", markers=", ".join(cfg["release"].get("markers") or []) or "-", dry=a.dry_run)
    while True:
        if r.round() == "released":
            return 0
        if a.once:
            return 1
        time.sleep(float(cfg["release"].get("interval_s") or 600))


if __name__ == "__main__":
    sys.exit(main())
