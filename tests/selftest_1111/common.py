# -*- coding: utf-8 -*-
"""Shared pieces for the restart / preflight / crash-retry self-tests. Everything runs in a throw-away
directory under /tmp: no machine is contacted and no real expect file is opened. The package under test
is the one in this repository."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

WATCH = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))    # repository root
sys.path.insert(0, WATCH)

from boobook_watch import config as C   # noqa: E402
from boobook_watch import i18n          # noqa: E402


def staged(path):
    """Absolute path of a file under test, e.g. staged('boobook_watch/up.py'), to show which copy was tested."""
    return os.path.join(WATCH, path)


def make_cfg(tmp, **over):
    """A config for a chain that runs on this computer alone: no GPU readout, tiny disks guard, fast ticks."""
    raw = {
        "lang": "zh",
        "display_tz": C.detect_local_tz() or "UTC",
        "watch_home": os.path.join(tmp, "watch"),
        "gpu": {"backend": "none"},
        "disks": {tmp: 1},
        "watchdog": {"tick_s": 0.1, "kill_grace_s": 1, "cpu_sample_s": 0,
                     "snapshot_steps": False, "require_first_episode": False,
                     "continue_on_fail": True, "crash_retries": 3},
        "patrol": {"expect_file": os.path.join(tmp, "expect.tsv"),
                   "expect_columns": ["host", "chain", "home", "plan_end", "owner", "note"],
                   "hosts_file": None, "out_dir": os.path.join(tmp, "patrol_out")},
        "up": {"code_dir": os.path.join(tmp, "code")},
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(raw.get(k), dict):
            raw[k].update(v)
        else:
            raw[k] = v
    path = os.path.join(tmp, "boobook.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=1)
    return C.load(path), path


def write_plan(tmp, name, steps, **over):
    plan = {"chain": name, "owner": "selftest", "plan_end": "23:59", "gpus": [], "steps": steps}
    plan.update(over)
    path = os.path.join(tmp, name + ".plan.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    return path


def run_watchdog(cfg_path, plan_path, timeout=180):
    """`boobook-box run` in the foreground, exactly as `start` would launch it (this repository's package)."""
    env = dict(os.environ, PYTHONPATH=WATCH, BOOBOOK_CONFIG=cfg_path)
    return subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", cfg_path, "run", plan_path],
                          cwd=WATCH, env=env, capture_output=True, text=True, timeout=timeout)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def home_of(cfg, chain):
    return os.path.join(os.path.expanduser(cfg["watch_home"]), chain)


class Temp:
    """with Temp() as t: ... -> t is a fresh directory under /tmp, removed afterwards."""

    def __enter__(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_selftest_")
        return self.tmp

    def __exit__(self, *exc):
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok - %s" % msg)
