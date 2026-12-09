"""`boobook <command> [args]`: one entry point. The old `boobook-<command>` names stay as aliases.

  init      write a deploy directory (asks at most four questions)
  doctor    what works on this computer
  up        start a chain on a machine ("local" = this one) and register it as expected
  patrol    read the machines, write the board; exit 0 / 1 / 2
  box       on a machine: start / run / stop / ack / show a chain
  board     print the board
  expect    list the expect file / prune rows of chains that have ended
  intake    card intake check
  relay     patrol from an always-on small machine
  snapshot  one machine snapshot
  done      exit 0 once a chain has ended (ALL_DONE / CHAIN_FAIL / STOPPED)
  steward   optional agent round after a patrol (off unless steward.enabled)
  release   optional marker-driven release loop on a machine (off unless release.enabled)
  external  optional watch of an outside long job, resumed once (off unless external.enabled)
"""
from __future__ import annotations

import importlib
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

COMMANDS = {"init": "init", "doctor": "doctor", "up": "up", "patrol": "patrol", "box": "watchdog",
            "board": "board", "expect": "expect", "intake": "intake", "relay": "relay", "snapshot": "snapshot", "done": "done", "steward": "steward",
            "release": "release", "external": "external"}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0 if argv else 2
    if argv[0] in ("-V", "--version"):
        from . import __version__
        print("boobook-watch " + __version__)
        return 0
    mod = COMMANDS.get(argv[0])
    if not mod:
        print("boobook: unknown command %r\n\n%s" % (argv[0], __doc__.strip()), file=sys.stderr)
        return 2
    sys.argv = ["boobook " + argv[0]] + argv[1:]
    return importlib.import_module("boobook_watch." + mod).main(argv[1:])


def _alias(name):
    def run():
        return main([name] + sys.argv[1:])
    return run


init = _alias("init")
doctor = _alias("doctor")
up = _alias("up")
patrol = _alias("patrol")
box = _alias("box")
board = _alias("board")
expect = _alias("expect")
intake = _alias("intake")
relay = _alias("relay")
snapshot = _alias("snapshot")
done = _alias("done")
steward = _alias("steward")
release = _alias("release")
external = _alias("external")

if __name__ == "__main__":
    sys.exit(main())
