#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Relay patrol (layer 3): the same patrol, run on an always-on relay machine by cron, so that
someone keeps a timestamped record while your own computer is off at night. It still pushes nothing.

Differences from the local patrol:
  * the probe is installed once on each machine at relay.probe_path; the relay only sends
    `probe DIR...` (no script over stdin), because its key is restricted to exactly that;
  * every round is appended to history/board_<date>.md and history/patrol_<date>.jsonl;
    pull them back in the morning and read them with `boobook-board FILE --timeline`.

  boobook-relay [--config C] round [--out-dir D]     one round (put this in cron, wrapped in flock)
  boobook-relay [--config C] keyline --pub "ssh-ed25519 AAAA... comment"
        print the authorized_keys line that limits a key to the read-only probe
  boobook-relay [--config C] cron                    print a suggested crontab line (installs nothing)
  boobook-relay [--config C] check HOST              verify one machine: probe works AND other commands are refused
(--config is also accepted after the sub-command.)

The tool never generates, copies or stores keys, and never writes ssh configs: the user creates a
dedicated key on the relay, installs the printed line on each machine and keeps host / port / user
in their own ssh_config (relay.ssh_config). See docs/relay.md.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import patrol as PT         # noqa: E402

OPTS = "no-port-forwarding,no-agent-forwarding,no-pty,no-X11-forwarding,no-user-rc"
SAFE_PATH = r"^/[A-Za-z0-9_./-]+$"


def forced_command(py, probe, root):
    """sshd runs this through the login shell with -c; $SSH_ORIGINAL_COMMAND is what the client asked for.
    set -f disables globbing; `set -- $X` only splits on whitespace, so ; | & $( ) are never interpreted.
    Allowed: `probe [DIR ...]` with every DIR under root, no '..', only [A-Za-z0-9_./-]."""
    import re
    for v in (py, probe, root):
        if not re.match(SAFE_PATH, v):
            raise ValueError("unsafe path %r" % v)
    if not root.endswith("/"):
        root += "/"
    deny = 'echo "boobook key: refused" >&2; exit 126'
    return (
        'set -f; set -- $SSH_ORIGINAL_COMMAND; '
        '[ "$1" = probe ] || { %(deny)s; }; shift; '
        'for d in "$@"; do '
        'case "$d" in %(root)s*) ;; *) %(deny)s;; esac; '
        'case "$d" in *..*|*[!A-Za-z0-9_./-]*) %(deny)s;; esac; '
        'done; '
        'exec %(py)s -I %(probe)s "$@" </dev/null'
    ) % {"deny": deny, "root": root, "py": py, "probe": probe}


def key_line(pub, cfg):
    pub = pub.strip()
    if not pub.startswith(("ssh-ed25519 ", "ecdsa-sha2-")) or "\n" in pub:
        raise ValueError("expected one public key line (ssh-ed25519 / ecdsa)")
    r = cfg["relay"]
    for k in ("python", "probe_path", "allowed_root"):
        if not str(r.get(k) or "").startswith("/"):
            raise ValueError("relay.%s must be an absolute path on the machine (got %r); a forced command cannot "
                             "expand ~ — write e.g. /home/<user>/boobook/probe.py" % (k, r.get(k)))
    cmd = forced_command(r["python"], r["probe_path"], r["allowed_root"])
    if "\\" in cmd:
        raise ValueError("no backslashes allowed in the command")
    # no from= on purpose: behind a NAT gateway the machine sees the gateway's address, not the relay's;
    # if your platform shows the real source address, add from="<relay address>" yourself.
    return 'command="%s",%s %s' % (cmd.replace('"', '\\"'), OPTS, pub)


def cron_line(cfg):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfgp = cfg.get("_path") or "<your boobook.json>"
    out = cfg["patrol"]["out_dir"]
    return ("*/30 * * * * /usr/bin/flock -n %s/.relay.lock /usr/bin/env PYTHONPATH=%s python3 -m boobook_watch.relay "
            "--config %s round >> %s/cron.log 2>&1" % (shlex.quote(out), shlex.quote(here), shlex.quote(cfgp), shlex.quote(out)))


def check(cfg, host, runner=subprocess.run):
    """Probe must answer; every other use of the key must be refused (exit 126 + marker, no output)."""
    ok = True
    root = cfg["relay"]["allowed_root"].rstrip("/") + "/"
    data, err, kind = PT.probe_host(cfg, host, [root + "watch"], "relay", runner)
    print(("probe ok · host %s · %d chains" % (data.get("host"), len(data.get("chains", [])))) if data else "probe FAILED: %s (%s)" % (err, kind))
    ok &= data is not None
    ssh = list(cfg["patrol"]["ssh"]) + (["-F", cfg["relay"]["ssh_config"]] if cfg["relay"].get("ssh_config") else [])
    tries = [["id"], ["cat", "/etc/hostname"], ["probe;id"], ["probe", root + "x;id"], ["probe", "/etc"],
             ["probe", root + "../../etc"], ["python3", "-"], ["bash", "-c", "'touch /tmp/boobook_pwned'"]]
    for tr in tries:
        r = runner(ssh + [host] + tr, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        refused = r.returncode == 126 and b"boobook key: refused" in r.stderr and not r.stdout.strip()
        ok &= refused
        print("refused %s · %s · rc=%d" % ("yes" if refused else "NO", " ".join(tr), r.returncode))
    for extra, what in ((["-tt"], "pty"), (["-W", "127.0.0.1:22"], "port forwarding")):
        try:
            r = runner(ssh + extra + [host] + (["probe"] if "-tt" in extra else []), stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
            refused = ("-W" in extra and r.returncode != 0 and b"SSH-" not in r.stdout) or \
                      ("-tt" in extra and b"PTY allocation request failed" in r.stderr)
        except subprocess.TimeoutExpired:
            refused = False
        ok &= refused
        print("refused %s · %s" % ("yes" if refused else "NO", what))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-relay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sub = []
    x = sp.add_parser("round")
    x.add_argument("--out-dir")
    sub.append(x)
    x = sp.add_parser("keyline")
    x.add_argument("--pub", required=True)
    sub.append(x)
    sub.append(sp.add_parser("cron"))
    x = sp.add_parser("check")
    x.add_argument("host")
    sub.append(x)
    for x in sub:   # "--config C" is accepted before or after the sub-command
        x.add_argument("--config", default=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    if a.cmd == "round":
        return PT.run_round(cfg, mode="relay", out_dir=a.out_dir, append_board=True)
    if a.cmd == "keyline":
        print(key_line(a.pub, cfg))
        return 0
    if a.cmd == "cron":
        print(cron_line(cfg))
        return 0
    return check(cfg, a.host)


if __name__ == "__main__":
    sys.exit(main())
