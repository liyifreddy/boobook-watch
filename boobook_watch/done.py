"""boobook-done CHAIN: has this chain really ended?

Exit 0 = ended (one of ALL_DONE / CHAIN_FAIL / STOPPED exists), 1 = not yet, 2 = no such chain directory.

Any ONE terminal flag ends a chain, so ask "does at least one exist", never "do all exist"
(a loop on `ls ALL_DONE CHAIN_FAIL STOPPED` waits for ever because two of them are always missing).
STOP is only a request: the watchdog then stops the step, finishes writing and writes STOPPED.
Treating STOP as the end lets a backup copy half a chain.

    until boobook-done mychain; do sleep 60; done; ./backup.sh

Read-only. Silent unless -v.
"""
from __future__ import annotations

import argparse
import os
import sys

from . import config as C
from .i18n import t

TERMINAL = ("ALL_DONE", "CHAIN_FAIL", "STOPPED")


def chain_dir(cfg, chain, home=None):
    return os.path.join(os.path.expanduser(home or os.environ.get("BOOBOOK_HOME") or cfg["watch_home"]), chain)


def check(d):
    """(rc, flag): rc 0 ended with flag, 1 not yet, 2 no directory."""
    if not os.path.isdir(d):
        return 2, None
    for f in TERMINAL:
        if os.path.exists(os.path.join(d, f)):
            return 0, f
    return 1, None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-done", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chain")
    ap.add_argument("--home", help="watch_home (default: config / $BOOBOOK_HOME)")
    ap.add_argument("--config")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    d = chain_dir(cfg, a.chain, a.home)
    rc, flag = check(d)
    if rc == 2:
        print(t(cfg, "done_no_dir", dir=d), file=sys.stderr)
    elif a.verbose:
        print(t(cfg, "done_yes", chain=a.chain, flag=flag) if rc == 0 else t(cfg, "done_not_yet", chain=a.chain))
    return rc


if __name__ == "__main__":
    sys.exit(main())
