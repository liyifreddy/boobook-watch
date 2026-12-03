#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""On-machine chain watchdog (layer 1). One watchdog per chain: it starts each step of a plan,
watches it, rescues what it can on the spot and writes down what it cannot.

Standard library only (Linux: fcntl, /proc, setsid). Two output files per chain:
  <watch_home>/<chain>/status.json   current state, rewritten every tick
  <watch_home>/<chain>/events.log    append-only: "time · level · one human sentence" + a JSON tail
Optional pushes go through notify.py (all off by default).

Rules (each one exists because the opposite went wrong in practice; see docs/design.md):
  * first thing: register (status.json + an events.log line). That line is the test alert.
  * relay on terminal state only: a step counts as done only if it ended by itself AND wrote its done
    flag (a known non-zero exit code stays a failure; claim files and log words are never trusted).
  * before EVERY new launch (first try, crash re-run, fallback): STOP, disks and the step's GPUs are checked.
    GPUs must be readable and empty. Exceptions, both explicit: waiting for a busy GPU times out after
    empty_wait_min and starts anyway with a ⚠️; an unreadable GPU waits with a ⛔ (gpu_unknown_policy "wait"),
    or starts after gpu_unknown_wait_min with a ⛔ ("start_after"). CPU-only = "gpus": [] or "gpu_check": false.
  * upstream failure does not block (continue_on_fail); a step with needs_ok is skipped instead.
  * each step runs in its own process group; PID + process start time go to pids/<step>.pid;
    stop works only through that file; we only wait for our own process groups.
  * crashes (rc 139 / 134 / SIGSEGV / SIGABRT / 137 = OOM or killed from outside, configurable) are re-run
    unchanged, at most crash_retries times; an adopted process (exit code never seen) that left no done flag
    gets the same re-run budget.
  * on failure a fixed fallback command from the plan runs instead (no human needed at night).
  * idle self-stop: the step's GPUs below idle_util for idle_min minutes -> stop, treat as failed (per step gpu_check).
  * a log that does not move is reported, never killed.
  * card intake (intake.py, off by default): with intake.require_intake every new process needs the card's
    passed intake credential; the compute noise floor (noise.py, off by default) only marks yellow.
  * disk guard: any disk below its threshold, or a disk path that cannot be read -> DISK_LOW, no new step
    starts; thresholds re-read every tick. The chain directory's own disk must keep home_min_free_mb.
  * a file that cannot be written (disk full) never crashes the watchdog: the line goes to stderr, no new
    step starts until writing works again, and the exit code is non-zero. A full disk may still leave the
    status stale: the patrol reports that through the heartbeat.
  * restart (machine reboot / watchdog restart): the previous run's CHAIN_FAIL / ALL_DONE / STOPPED are renamed
    (never deleted) to <name>.keep_<stamp> and its last state is kept in status.json (last_end_state), so a
    restart cannot hide why the night before stopped. A live step process is adopted FIRST (PID and start time
    both match; its mode main / crash_retry / fallback comes from the PID file), before any done-flag skip
    or GPU wait; after it ends it is judged like any other try. Steps with done flags and no live process are skipped.
  * same (step, kind) alert at most once per dedup window; at most hourly_cap per hour (⛔ never capped).
  * a machine snapshot (who else is on the GPU / CPU) is written at each step start and end.

Usage:
  boobook-box [--config C] start PLAN.json     start in the background (setsid); returns 0 only after it registered
  boobook-box [--config C] run   PLAN.json     foreground (start calls this)
  boobook-box stop  --chain NAME [--home H] [--by WHO]
  boobook-box ack   --chain NAME [--home H] --by WHO --note TEXT
  boobook-box show  --chain NAME [--home H]
Plan format: docs/plan-schema.md.
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import first_episode as FE   # noqa: E402
from . import intake as IN          # noqa: E402
from . import noise as NZ           # noqa: E402
from . import notify as N          # noqa: E402
from . import probe as P           # noqa: E402
from .i18n import t                # noqa: E402

RUNNING_STATES = ("admitting", "registered", "running", "waiting_gpu", "waiting_disk")
PLAN_KEYS = ("idle_min", "idle_util", "crash_retries", "crash_rcs", "stale_min", "empty_mem_mb", "empty_wait_min",
             "continue_on_fail", "snapshot_steps", "on_chain_end")


def short(s, n=70):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n] + "…"


def step_succeeded(rc, has_done, how):
    """The one relay rule: a step counts as done only if it ended by itself AND its done flag exists.
    rc 0 without the flag is a failure; rc None (adopted process) with the flag is a success."""
    return how == "exit" and bool(has_done) and rc in (0, None)


def is_crash(how, rc, has_done, crash_rcs):
    """A step that ended by itself, left no done flag, and died as a crash: a crash exit code
    (139 / 134 / SIGSEGV / SIGABRT from the config, plus 137 / -9 = OOM or an outside SIGKILL: 137 when a shell
    reports its killed child, -9 when the step's own leader was killed), or an adopted process whose exit code we
    never saw (rc None). -> bool."""
    if how != "exit" or has_done:
        return False
    return rc is None or int(rc) in (set(int(x) for x in crash_rcs) | {137, -9})


def resolve_home(plan, cfg):
    return os.path.expanduser(plan.get("watch_home") or os.environ.get("BOOBOOK_HOME") or os.environ.get("WATCH_HOME") or cfg["watch_home"])


class Watchdog:
    def __init__(self, plan_path, cfg=None):
        self.plan_path = os.path.abspath(plan_path)
        with open(plan_path, encoding="utf-8") as f:
            self.plan = json.load(f)
        p = self.plan
        self.cfg = cfg or C.load(p.get("config"))
        w = self.cfg["watchdog"]
        self.opt = {k: p.get(k, w.get(k)) for k in PLAN_KEYS}
        self.tick = float(w["tick_s"])
        self.chain = p["chain"]
        if not re.fullmatch(r"[A-Za-z0-9_.\-\u4e00-\u9fff]+", self.chain):
            raise SystemExit("chain name must be a plain directory name: %r" % self.chain)
        self.home = os.path.join(resolve_home(p, self.cfg), self.chain)
        os.makedirs(os.path.join(self.home, "pids"), exist_ok=True)
        self.status_path = os.path.join(self.home, "status.json")
        self.events_path = os.path.join(self.home, "events.log")
        self.box = p.get("host") or p.get("box") or self.cfg.get("host") or P.hostname()
        self.hostname = P.hostname()       # events carry both: the alias above (what the board uses) and this
        self.gpus = p.get("gpus", [0])
        bad = steps_preflight(p, self.cfg, check_done_dir=True)      # the same check as start, for a direct `run`
        if bad:
            raise SystemExit(bad)
        # done flags may be written "~/..." (intake plans are made on another computer): expanded here, plan kept as is;
        # the fallback's done flag too, or a fallback that wrote it would be judged "no done flag"
        self.steps = [dict(st, done=os.path.expanduser(st["done"]),
                           **({"fallback": dict(st["fallback"], done=os.path.expanduser(st["fallback"]["done"]))}
                              if isinstance(st.get("fallback"), dict) and st["fallback"].get("done") else {}))
                      for st in p["steps"]]
        self.disk_limits = dict(p.get("disks") or self.cfg["disks"])
        self.sinks = N.make_sinks(self.cfg)
        self.alert_seen = {}       # (step, kind) -> [first_ts, last_written_ts, count]
        self.hour_log = []
        self.last_alert = None
        self.cur = None
        self.residue = []          # processes of ours still alive after a stop / at chain end
        self.residue_block = False # leftovers we could not kill: no new step may start
        self.results = {}          # step -> ok / fail / skip / fallback_ok / fallback_fail / stopped
        self.last_end = None       # how the previous run ended: kept across restarts, shown in status.json
        self.disk_low = False
        self.started = time.time()
        self.state = "registered"
        self.gpu = []
        self.gpu_apps = []
        self.gpu_err = None
        self.disks = {}
        self.load = None
        self.io_err = None         # {"path", "err", "since"} while a write fails
        self.io_failed = False     # any write failed during this run -> non-zero exit
        self.sigterm = False
        # plan_end is resolved ONCE, at the first registration; a restart reuses the stored absolute value
        # (re-reading "08:30" hours later would move the deadline to tomorrow)
        self.plan_end_epoch = self.stored_plan_end()
        if self.plan_end_epoch is None:
            self.plan_end_epoch = C.parse_time(p.get("plan_end"), self.cfg, self.started)
        # deadlines (optional; absent = off): no_new_after = start nothing new, hard_stop_at = stop this chain's processes.
        # Resolved once like plan_end; a restart reuses the stored absolute value.
        self.deadline = {}
        for k in ("no_new_after", "hard_stop_at"):
            if p.get(k):
                self.deadline[k] = self.stored_epoch(k) or C.parse_time(p.get(k), self.cfg, self.started)
        self.deadline_hit = set()    # which deadlines have passed (and been announced)
        # first-episode readout gate: no later step starts until the first episode's readout is complete
        self.fe, self.fe_refusal = FE.rule(p, self.cfg)
        if self.fe is None:
            self.fe_status = None
        elif "exempt" in self.fe:
            self.fe_status = {"state": "exempt", "why": self.fe["exempt"]}
        else:
            self.fe_status = {"state": "waiting", "file": self.fe["file"], "step": self.fe["step"], "why": None}
        self.fe_block = False
        # card intake: an intake plan runs the fixed protocol; every other chain needs the card's passed credential
        self.home_root = resolve_home(p, self.cfg)
        self.is_intake = IN.is_intake(p)
        if self.is_intake:
            self.opt["continue_on_fail"] = False
        self.intake_block = None     # why new processes may not start (admission failed)
        self.intake_fp = None
        self.intake_status = None
        self.noise = None            # noise.Tracker when noise.enabled


    # ---------------- helpers
    def stored_plan_end(self):
        """plan_end_epoch from this chain's existing status.json, if it belongs to the same chain and the same plan_end."""
        try:
            with open(self.status_path, encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            return None
        if old.get("chain") == self.chain and old.get("plan_end") == self.plan.get("plan_end") and old.get("plan_end_epoch"):
            return old["plan_end_epoch"]
        return None

    def stored_epoch(self, key):
        """<key>_epoch from this chain's existing status.json, if it belongs to the same chain and the same plan value."""
        try:
            with open(self.status_path, encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            return None
        d = old.get("deadlines") or {}
        if old.get("chain") == self.chain and (d.get(key) or {}).get("plan") == self.plan.get(key):
            return (d.get(key) or {}).get("epoch")
        return None

    def deadline_due(self, key):
        """True once the deadline `key` has passed. The first time: write its flag and say so."""
        ep = self.deadline.get(key)
        if ep is None or time.time() < ep:
            return False
        if key not in self.deadline_hit:
            self.deadline_hit.add(key)
            if key == "no_new_after":
                self.put(os.path.join(self.home, "STOP_NEW"), "no_new_after %s\n" % self.iso(ep))
                self.alert("ℹ️", "no_new_after", self.T("no_new_what", at=self.iso(ep)), self.T("no_new_did"),
                           self.T("nothing"), self.status_path, step="-")
            else:
                self.put(os.path.join(self.home, "STOP"), "hard_stop_at %s\n" % self.iso(ep))
                self.alert("⚠️", "hard_stop_at", self.T("hard_stop_what", at=self.iso(ep)), self.T("hard_stop_did"),
                           self.T("nothing"), self.status_path, step="-")
        return True

    def T(self, key, **kw):
        return t(self.cfg, key, **kw)

    def iso(self, ts):
        return C.iso(ts, self.cfg)

    def state_text(self):
        if self.state == "done" and self.fallback_names():
            return self.T("state_done_fallback", names="、".join(self.fallback_names()))
        return self.T("state_" + self.state)

    def fallback_names(self):
        return [k for k, v in self.results.items() if v == "fallback_ok"]

    # ---------------- output
    def alert(self, level, kind, what, did, todo, see=None, step=None, push=True):
        """level: ⛔ act now / ⚠️ look / ℹ️ record only."""
        step = step or (self.cur or {}).get("name") or "-"
        key = (step, kind)
        now = time.time()
        rec = self.alert_seen.get(key)
        dedup = float(self.cfg["watchdog"]["dedup_s"])
        cap = int(self.cfg["watchdog"]["hourly_cap"])
        if rec and now - rec[1] < dedup:
            rec[2] += 1
            if self.last_alert and self.last_alert.get("kind") == kind and self.last_alert.get("step") == step:
                self.last_alert["repeat"] = rec[2]
            return
        self.hour_log = [x for x in self.hour_log if now - x < 3600]
        if len(self.hour_log) >= cap and level != "⛔":
            kind, what, did, todo, see = ("too_many", self.T("too_many_what", cap=cap), self.T("too_many_did"),
                                          self.T("too_many_todo"), self.events_path)
            if (step, kind) in self.alert_seen and now - self.alert_seen[(step, kind)][1] < dedup:
                return
            key = (step, kind)
            rec = None
        self.hour_log.append(now)
        self.alert_seen[key] = [rec[0] if rec else now, now, (rec[2] + 1) if rec else 1]
        see = see or self.events_path
        text = self.T("alert_line", host=self.box, chain=self.chain, step=step, what=what, did=did, todo=todo, see=see)
        j = {"ts": self.iso(now), "epoch": int(now), "level": level, "kind": kind, "box": self.box, "hostname": self.hostname,
             "chain": self.chain, "step": step, "what": what, "did": did, "todo": todo, "see": see, "text": text,
             "owner": self.plan.get("owner"), "exp_id": self.plan.get("exp_id")}
        self.last_alert = dict(j, repeat=1)
        line = "%s · %s · %s\t%s\n" % (C.hm(now, self.cfg), level, text, json.dumps(j, ensure_ascii=False))
        self.put(self.events_path, line, "a")
        try:
            print(line, end="", flush=True)
        except OSError:
            pass
        if push and self.sinks:
            for name, err in N.dispatch(self.sinks, j):
                self.alert("ℹ️", "notify_fail", self.T("notify_fail_what", sink=name, err=err), self.T("notify_fail_did"),
                           self.T("notify_fail_todo", sink=name), step=step, push=False)

    def info(self, kind, what):
        now = time.time()
        j = {"ts": self.iso(now), "epoch": int(now), "level": "·", "kind": kind, "box": self.box, "hostname": self.hostname,
             "chain": self.chain, "step": (self.cur or {}).get("name", "-"), "what": what}
        self.put(self.events_path, "%s · · %s\t%s\n" % (C.hm(now, self.cfg), self.T("info_line", host=self.box, chain=self.chain,
                                                                                    what=what), json.dumps(j, ensure_ascii=False)), "a")

    def stopping(self):
        """STOP file written, or SIGTERM received (kept in memory too: the STOP file may not be writable)."""
        if self.deadline and self.deadline_due("hard_stop_at"):
            return True
        return self.sigterm or os.path.exists(os.path.join(self.home, "STOP"))

    def on_sigterm(self, *_):
        self.sigterm = True
        self.put(os.path.join(self.home, "STOP"), "SIGTERM\n")

    # ---------------- writing that never crashes the watchdog
    def put(self, path, text, mode="w"):
        """Write / append one file. A failure (disk full, ...) is recorded, sent to stderr, and returns False."""
        try:
            with open(path, mode, encoding="utf-8") as f:
                f.write(text)
            return True
        except OSError as e:
            self.io_fail(path, e)
            return False

    def io_fail(self, path, e):
        self.io_failed = True
        first = self.io_err is None
        if first:
            self.io_err = {"path": path, "err": "%s: %s" % (type(e).__name__, e.strerror or e), "since": int(time.time())}
        try:   # last resort: stderr (watchdog.out); may itself fail when it lives on the same full disk
            sys.stderr.write("%s ⛔ %s\n" % (C.hm(time.time(), self.cfg), self.T("write_fail_what", path=path, err=repr(e))))
            sys.stderr.flush()
        except Exception:
            pass

    def writable(self):
        """Can the chain directory take logs again? (status written, events.log appendable, home disk above its minimum)"""
        if self.io_err is None:
            return True
        old, self.io_err = self.io_err, None
        self.write_status()
        ok = self.io_err is None and self.put(self.events_path, "", "a") and not self.home_low()
        if ok:
            self.info("write_ok", "writing works again (failed since %s: %s)" % (C.hm(old["since"], self.cfg), old["path"]))
            return True
        self.io_err = self.io_err or old
        return False

    def home_low(self):
        lim = int(self.cfg["watchdog"].get("home_min_free_mb") or 0)
        v = self.disks.get(os.path.dirname(self.home)) or P.disks([os.path.dirname(self.home)])[os.path.dirname(self.home)]
        return bool(lim) and (v.get("free_mb") is None or v["free_mb"] < lim)

    def write_status(self):
        c = self.cur or {}
        prog, eta = self.progress()
        now = time.time()
        st = {
            "schema": 2, "box": self.box, "chain": self.chain, "plan": self.plan_path, "state": self.state,
            "state_code": self.state, "state_text": self.state_text(), "exp_id": self.plan.get("exp_id"),
            "heartbeat": self.iso(now), "heartbeat_epoch": int(now), "watchdog_pid": os.getpid(),
            "started": self.iso(self.started), "plan_end": self.plan.get("plan_end"),
            "plan_end_epoch": int(self.plan_end_epoch) if self.plan_end_epoch else None,
            "plan_end_abs": self.iso(self.plan_end_epoch), "display_tz": C.zone_name(self.cfg), "owner": self.plan.get("owner"),
            "residual": list(getattr(self, "residue", []) or []),
            "step": c.get("name"), "step_index": (c.get("i", -1) + 1) if c else None, "steps_total": len(self.steps),
            "step_pid": c.get("pid"), "step_log": c.get("log"), "step_started": self.iso(c.get("t0")),
            "step_try": c.get("try"), "step_mode": c.get("mode"), "step_adopted": bool(c.get("adopted")),
            "log_age_s": self.log_age(), "progress": prog, "eta": self.iso(eta), "eta_epoch": int(eta) if eta else None,
            "gpus_watched": self.gpus, "gpu": self.gpu, "gpu_apps": self.gpu_apps, "load": self.load,
            "disk_free_mb": self.disks, "disk_low": self.disk_low, "gpu_err": self.gpu_err, "io_error": self.io_err,
            "results": self.results, "last_alert": self.last_alert, "first_episode": self.fe_status,
            "last_end_state": (self.last_end or {}).get("state"),
            "last_end_at": (self.last_end or {}).get("at"),
            "last_end_marker": (self.last_end or {}).get("marker"),
            "intake": self.intake_status, "noise": self.noise.status() if self.noise else None,
            "alert_counts": {"%s|%s" % k: v[2] for k, v in self.alert_seen.items()},
        }
        if self.deadline:
            st["deadlines"] = {k: {"plan": self.plan.get(k), "epoch": int(v) if v else None, "at": self.iso(v),
                                   "passed": k in self.deadline_hit} for k, v in self.deadline.items()}
        if self.plan.get("rate"):
            st["rate"] = self.plan["rate"]   # what the patrol counts for the output-rate line (patrol.rate)
        if self.cfg["watchdog"].get("legacy_state_words"):   # readers written for v1 compare these exact words
            zh = dict(self.cfg, lang="zh", messages={})
            fb = self.fallback_names()
            st["state"] = (t(zh, "state_done_fallback", names="、".join(fb)) if self.state == "done" and fb
                           else t(zh, "state_" + self.state))
        tmp = self.status_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.status_path)
        except OSError as e:
            self.io_fail(self.status_path, e)

    def snapshot(self, step, phase, tryno):
        """'What else was on this machine' at step start / end, kept next to the chain and, if asked, next to the run."""
        if not self.opt["snapshot_steps"]:
            return
        try:
            snap = P.host_snapshot([os.path.dirname(self.home)], list(self.disk_limits), self.cfg["gpu"]["backend"],
                                   self.cfg["gpu"].get("fake_file"), self.cfg.get("own_users") or (),
                                   float(self.cfg["watchdog"]["cpu_sample_s"]))
            pc = self.cfg["patrol"]
            why = P.contention(snap, pc["other_gpu_mem_mb"], pc["other_cpu_pct"], pc["load_per_cpu"])
            snap.update({"chain": self.chain, "step": step["name"], "phase": phase, "try": tryno,
                         "exp_id": step.get("exp_id") or self.plan.get("exp_id"),
                         "contention": [{"kind": k, **v} for k, v in why], "ts": self.iso(snap["now"])})
            d = os.path.join(self.home, "snapshots")
            os.makedirs(d, exist_ok=True)
            name = "%s_%s_try%d.json" % (step["name"], phase, tryno)
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                json.dump(snap, f, ensure_ascii=False, indent=1)
            extra = step.get("snapshot_dir") or self.plan.get("snapshot_dir")
            if extra:
                os.makedirs(extra, exist_ok=True)
                shutil.copyfile(os.path.join(d, name), os.path.join(extra, "boobook_%s_%s" % (self.chain, name)))
        except Exception as e:  # a snapshot must never break the chain
            self.info("snapshot_err", "snapshot failed: %r" % e)

    # ---------------- progress / ETA
    def log_age(self):
        lg = (self.cur or {}).get("log")
        if not lg:
            return None
        try:
            return int(time.time() - os.path.getmtime(lg))
        except OSError:
            return None

    def progress(self):
        c = self.cur
        if not c or "t0" not in c:
            return None, None
        st = self.steps[c["i"]]
        now = time.time()
        remain, prog = None, None
        rx = st.get("progress_regex")
        if rx and c.get("log"):
            try:
                with open(c["log"], "rb") as f:
                    f.seek(0, 2)
                    f.seek(max(0, f.tell() - 65536))
                    tail = f.read().decode("utf-8", "replace")
                ms = list(re.finditer(rx, tail))
                if ms:
                    x, y = float(ms[-1].group(1)), float(ms[-1].group(2))
                    prog = "%g/%g" % (x, y)
                    if x > 0 and y > 0:
                        remain = (now - c["t0"]) * (y - x) / x
            except (OSError, ValueError, IndexError, re.error):
                pass
        if remain is None and st.get("eta_min"):
            remain = max(0, c["t0"] + st["eta_min"] * 60 - now)
        if remain is None:
            return prog, None
        rest = sum(s.get("eta_min", 0) for s in self.steps[c["i"] + 1:]) * 60
        return prog, now + remain + rest

    # ---------------- GPU and disks
    def probe(self):
        g = self.cfg["gpu"]
        self.gpu, self.gpu_apps, self.gpu_err = P.gpu_query(g["backend"], g.get("fake_file"))
        if self.opt["empty_mem_mb"] == "auto" and getattr(self, "empty_base", None) is None and self.gpu:
            self.empty_base = {x.get("index"): int(x.get("mem_mb") or 0) for x in self.gpu}   # baseline at start
        try:
            self.load = {"loadavg": [round(x, 2) for x in os.getloadavg()], "ncpu": os.cpu_count()}
        except OSError:
            self.load = None
        try:  # thresholds re-read from the plan file every tick: change them at night without restarting
            with open(self.plan_path, encoding="utf-8") as f:
                d = json.load(f).get("disks")
            if isinstance(d, dict) and d:
                self.disk_limits = d
        except (OSError, ValueError):
            pass
        limits = dict(self.disk_limits)
        hk, hlim = os.path.dirname(self.home), int(self.cfg["watchdog"].get("home_min_free_mb") or 0)
        self.disks = P.disks(limits)
        if hlim and hk not in self.disks:
            self.disks.update(P.disks([hk]))
        low = [(d, f, lim) for d, lim in limits.items() for f in [self.disks.get(d, {}).get("free_mb")]
               if f is not None and f < lim]
        hf = self.disks.get(hk, {}).get("free_mb")
        home_low = bool(hlim) and hf is not None and hf < hlim
        bad = [(d, v.get("error")) for d, v in self.disks.items() if v.get("free_mb") is None]
        flag = os.path.join(self.home, "DISK_LOW")
        if (low or bad or home_low) and not self.disk_low:
            self.disk_low = True
            items = [self.T("disk_item", path=d, free=f, lim=lim) for d, f, lim in low]
            if home_low:
                items.append(self.T("home_low_what", free=hf, lim=hlim))
            items += [self.T("disk_bad_what", desc="%s (%s)" % (d, e)) for d, e in bad]
            for d in [d for d, _, _ in low] + ([hk] if home_low else []):   # which directories are biggest (report only)
                big = P.largest_dirs(d, top=5, budget_s=float(self.cfg["watchdog"].get("largest_dirs_budget_s", 10)))
                if big["top"]:
                    items.append(self.T("disk_largest", path=d, big=", ".join(
                        "%s %.1fG" % (x["dir"], x["mb"] / 1024) for x in big["top"]) + (" …" if big["partial"] else "")))
            desc = "; ".join(items)
            self.put(flag, "%s %s\n" % (self.iso(time.time()), desc))
            what = self.T("disk_low_what", desc=desc) if (low or home_low) else desc
            did = self.T("disk_low_did") if (low or home_low) else self.T("disk_bad_did")
            todo = self.T("disk_low_todo") if (low or home_low) else self.T("disk_bad_todo")
            self.alert("⛔", "disk_low", what, did, todo, flag)
        elif not (low or bad or home_low) and self.disk_low:
            self.disk_low = False
            try:
                if os.path.exists(flag):
                    os.replace(flag, flag + ".cleared_" + C.now_dt(self.cfg).strftime("%m%d_%H%M%S"))
            except OSError as e:
                self.io_fail(flag, e)
            self.alert("ℹ️", "disk_ok", self.T("disk_ok_what"), self.T("disk_ok_did"), self.T("nothing"), self.status_path)

    def mine(self, st):
        ids = st.get("gpus", self.gpus)
        return [g for g in self.gpu if g["index"] in ids]

    def card_words(self):
        gs = self.mine({})
        if not gs:
            return self.T("card_unknown", gpus=self.gpus)
        if all(g["util"] < self.opt["idle_util"] and g["mem_mb"] < self.empty_lim(g) for g in gs):
            return self.T("card_empty", gpus=self.gpus)
        desc = ", ".join("%d%% %dMB" % (g["util"], g["mem_mb"]) for g in gs) or self.T("unreadable")
        return self.T("card_other", gpus=self.gpus, desc=desc)

    def need_gpus(self, st):
        """GPUs this step needs to be empty before it starts; [] = explicitly CPU-only (or GPU readout switched off)."""
        if not st.get("gpu_check", True) or self.cfg["gpu"]["backend"] == "none":
            return []
        return list(st.get("gpus", self.gpus) or [])

    def gpu_state(self, st):
        """-> ('cpu' | 'empty' | 'busy' | 'unknown', gpus or reason). A GPU missing from the readout is 'unknown', never 'empty'."""
        need = self.need_gpus(st)
        if not need:
            return "cpu", []
        by = {g.get("index"): g for g in self.gpu}
        missing = [i for i in need if i not in by]
        if missing:
            return "unknown", "%s %s" % (missing, self.gpu_err or self.T("gpu_missing"))
        gs = [by[i] for i in need]
        return ("empty" if all(g["mem_mb"] < self.empty_lim(g) for g in gs) else "busy"), gs

    def empty_lim(self, g):
        """MB below which this GPU counts as empty. "auto": the memory it held when the watchdog started
        (a desktop, a display server) + empty_auto_margin_mb; fixed per GPU for the chain's whole life."""
        v = self.opt["empty_mem_mb"]
        if v != "auto":
            return v
        base = getattr(self, "empty_base", None)
        if base is None:
            base = self.empty_base = {}
        i = g.get("index")
        if i not in base:
            base[i] = int(g.get("mem_mb") or 0)
        return base[i] + int(self.cfg["watchdog"].get("empty_auto_margin_mb", 1024))

    def card_empty(self, st):
        k, gs = self.gpu_state(st)
        return k in ("cpu", "empty"), (gs if isinstance(gs, list) else [])

    def gate(self, i, st):
        """Checks before EVERY new launch (never before adopting a running process): STOP, writable chain dir,
        disks, the step's GPUs. -> True = launch now, False = STOP was written."""
        name = st["name"]
        w = self.cfg["watchdog"]
        if getattr(self, "residue_block", False):
            return False               # an earlier attempt left processes we could not kill: start nothing new
        if not self.admitted(name):
            return False
        if self.deadline and self.deadline_due("no_new_after"):
            return False               # past no_new_after: the step that is running finished; nothing new starts
        t_busy = t_unk = None
        unk_alerted = False
        while True:
            if self.stopping():
                return False
            self.probe()
            wait = None
            if self.io_err and not self.writable():
                wait = "waiting_disk"
                self.alert("⛔", "write_fail", self.T("write_fail_what", path=self.io_err["path"], err=self.io_err["err"]),
                           self.T("write_fail_did"), self.T("write_fail_todo"), step=name)
            elif self.disk_low:
                wait = "waiting_disk"
            else:
                kind, gs = self.gpu_state(st)
                now = time.time()
                if kind in ("cpu", "empty"):
                    return True
                if kind == "unknown":
                    t_busy = None
                    t_unk = t_unk or now
                    lim = float(w.get("gpu_unknown_wait_min") or 0)
                    if w.get("gpu_unknown_policy") == "start_after" and now - t_unk >= lim * 60:
                        self.alert("⛔", "gpu_unknown_start", self.T("gpu_unknown_what", gpus=self.need_gpus(st), why=gs),
                                   self.T("gpu_unknown_did_start", m=lim), self.T("gpu_unknown_todo"), step=name)
                        return True
                    if not unk_alerted:
                        unk_alerted = True
                        self.alert("⛔", "gpu_unknown", self.T("gpu_unknown_what", gpus=self.need_gpus(st), why=gs),
                                   self.T("gpu_unknown_did_wait"), self.T("gpu_unknown_todo"), step=name)
                else:
                    t_unk = None
                    t_busy = t_busy or now
                    if now - t_busy > self.opt["empty_wait_min"] * 60:
                        self.alert("⚠️", "card_busy", self.T("card_busy_what", mem="/".join(str(g["mem_mb"]) for g in gs),
                                                             m=self.opt["empty_wait_min"]),
                                   self.T("card_busy_did"), self.T("card_busy_todo"), step=name)
                        return True
                wait = "waiting_gpu"
            self.state = wait
            self.cur = {"i": i, "name": name, "t0": time.time(), "log": None}
            self.write_status()
            time.sleep(self.tick)

    def admitted(self, step):
        """Admission before every new process (first try, crash re-run, fallback, first episode, the rest)."""
        if self.is_intake or not IN.required(self.cfg):
            return True
        why = self.intake_block or IN.admission(self.cfg, self.plan, self.home_root)
        if not why:
            return True
        self.intake_block = why
        self.intake_status = {"state": "refused", "why": why}
        self.alert("⛔", "intake_refused", self.T("intake_refused_what", why=why), self.T("intake_refused_did"),
                   self.T("intake_refused_todo"), IN.cred_path(self.home_root), step=step)
        return False

    def gate_failed(self, name):
        self.results[name] = "intake_refused" if self.intake_block else "stopped"
        return self.results[name]

    def card_idle(self, st):
        gs = self.mine(st)
        return bool(gs) and all(g["util"] < self.opt["idle_util"] for g in gs)

    # ---------------- one step
    def launch(self, i, cmd, log, mode, tryno):
        st = self.steps[i]
        os.makedirs(os.path.dirname(log) or ".", exist_ok=True)
        with open(log, "a") as lf:
            lf.write("\n# %s boobook-watch starts: %s (try %d, %s)\n" % (self.iso(time.time()), cmd, tryno, mode))
            lf.flush()
            env = dict(os.environ, BOOBOOK_CHAIN=self.chain, BOOBOOK_STEP=st["name"],
                       BOOBOOK_DONE=os.path.expanduser(str(st.get("done") or "")),
                       WATCH_CHAIN=self.chain, WATCH_STEP=st["name"])   # WATCH_* kept for steps written for v1
            if self.deadline.get("no_new_after"):     # a step that runs many episodes checks this file before each one
                env["BOOBOOK_STOP_NEW"] = os.path.join(self.home, "STOP_NEW")
            if self.is_intake:        # the protocol runs on every protocol GPU that passed the hardware check
                bad = set((self.intake_fp or {}).get("hw") and IN.hw_bad(self.intake_fp["hw"]) or [])
                env["BOOBOOK_INTAKE_GPUS"] = ",".join(str(g) for g in IN.protocol(self.cfg)["gpus"] if int(g) not in bad)
            p = subprocess.Popen(["bash", "-c", cmd], stdout=lf, stderr=subprocess.STDOUT, cwd=st.get("cwd") or None,
                                 env=env, start_new_session=True)
        pidf = os.path.join(self.home, "pids", "%s.pid" % st["name"])
        # "pid start mode try": readers of v1 use the first two fields only
        self.put(pidf, "%d %s %s %d\n" % (p.pid, P.proc_start(p.pid), mode, tryno))
        self.cur = {"i": i, "name": st["name"], "pid": p.pid, "proc": p, "log": log, "t0": time.time(),
                    "try": tryno, "mode": mode, "idle_since": None, "stale_alerted": False, "pidf": pidf}
        self.state = "running"
        self.info("start_step", self.T("info_started", step=st["name"], mode=self.T("mode_" + mode), n=tryno, pid=p.pid))
        if self.noise:
            self.noise.start_step(st, "first_episode" if mode == "first_episode" else "rest", tryno, self.need_gpus(st) or self.gpus)
        self.snapshot(st, "start", tryno)
        return p

    def kill_cur(self):
        c = self.cur
        try:
            os.killpg(c["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass                     # the group leader is gone, but children may still be there: sweep below
        end = time.time() + float(self.cfg["watchdog"]["kill_grace_s"])
        while time.time() < end:
            if c.get("proc") is not None and c["proc"].poll() is not None:
                break
            if c.get("proc") is None and not P.group_alive(c["pid"]):
                break
            time.sleep(min(1.0, self.tick))
        try:
            os.killpg(c["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.sweep(c.get("name"), self.T("stop_reason_step"))

    # ---------------- leftovers
    def tagged_procs(self, step=None):
        """Pids that still carry this chain's (and step's) environment tag.

        A step that daemonises, calls setsid or is re-parented leaves its process group; killpg then
        misses it and the card is left computing for a chain that is finished. Seen in practice: a runner
        kept running at 23 % GPU / 3.3 GB after its step had been stopped, and the next chain
        would have fought it for the card. The tag is put into the environment at launch, so this finds
        them wherever they went. Read-only: /proc only, and never a process in state D."""
        want = [("BOOBOOK_CHAIN", self.chain)]
        if step:
            want.append(("BOOBOOK_STEP", step))
        me, out = os.getpid(), []
        try:
            names = os.listdir("/proc")
        except OSError:
            return out
        for d in names:
            if not d.isdigit() or int(d) == me:
                continue
            pid = int(d)
            st = P.proc_stat(pid)
            if not st or st[0] in ("D", "X", "Z"):
                continue
            try:
                with open("/proc/%d/environ" % pid, "rb") as f:
                    env = f.read().split(b"\0")
            except OSError:
                continue
            if all(("%s=%s" % kv).encode() in env for kv in want):
                out.append(pid)
        return out

    def sweep(self, step, why):
        """Terminate what is left of this chain (or step), then SIGKILL, and say so.

        Reports a ⛔ when anything was still alive after the normal stop: that is the case nobody
        could see before (the chain said "stopped", the card kept computing)."""
        pids = self.tagged_procs(step)
        if not pids:
            self.residue = []
            return []
        for p in pids:
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        end = time.time() + float(self.cfg["watchdog"]["kill_grace_s"])
        while time.time() < end and any(P.pid_alive(p) for p in pids):
            time.sleep(min(0.5, self.tick))
        left = [p for p in pids if P.pid_alive(p)]
        for p in left:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        end = time.time() + float(self.cfg["watchdog"]["kill_grace_s"])   # a GPU process takes seconds to exit
        while time.time() < end and any(P.pid_alive(p) for p in left):    # even after SIGKILL (driver teardown)
            time.sleep(min(0.5, self.tick))
        dead = [p for p in left if P.pid_alive(p)]
        self.residue = [{"pid": p, "cmd": P.cmdline(p, 80)} for p in pids]
        self.alert("⛔", "step_residue",
                   self.T("residue_what", n=len(pids), step=step or self.chain, why=why,
                          pids=", ".join(str(p) for p in pids[:8])),
                   self.T("residue_did", n=len(left), killed=len(left) - len(dead)),
                   self.T("residue_todo"), self.status_path, step=step or "-")
        return dead

    def wait_step(self):
        """Watch the current step until it ends. -> (rc or None, 'exit' | 'idle_stop' | 'stopped')."""
        c = self.cur
        st = self.steps[c["i"]]
        while True:
            rc = c["proc"].poll() if c.get("proc") is not None else (None if P.group_alive(c["pid"]) else "gone")
            self.record_members(c)
            if rc is not None:
                return (None if rc == "gone" else rc), "exit"
            if self.stopping():
                self.kill_cur()
                return None, "stopped"
            if self.fe_waiting(st) and self.fe_tick(c) == "bad":
                self.kill_cur()
                return None, "first_episode_bad"
            if self.deadline:
                self.deadline_due("no_new_after")     # writes STOP_NEW on time even while a long step runs
            self.probe()
            self.noise_tick(c, st)
            age = self.log_age()
            if age is not None and age > self.opt["stale_min"] * 60 and not c["stale_alerted"]:
                c["stale_alerted"] = True
                self.alert("⛔", "log_stale", self.T("log_stale_what", m=age // 60, pid=c["pid"]), self.T("log_stale_did"),
                           self.T("log_stale_todo"), c["log"])
            elif age is not None and age < 60 and c["stale_alerted"]:
                c["stale_alerted"] = False
            if self.need_gpus(st) and self.gpu:
                if self.card_idle(st):
                    c["idle_since"] = c["idle_since"] or time.time()
                    if (time.time() - c["idle_since"]) / 60 >= self.opt["idle_min"]:
                        self.kill_cur()
                        return None, "idle_stop"
                else:
                    c["idle_since"] = None
            self.write_status()
            time.sleep(self.tick)

    def noise_tick(self, c, st):
        if not self.noise:
            return
        try:
            if self.noise.step is None or self.noise.step.get("name") != st["name"]:
                self.noise.start_step(st, "first_episode" if c.get("mode") == "first_episode" else "rest", c.get("try") or 1,
                                      self.need_gpus(st) or self.gpus)
            # ours = the step's group plus everything carrying this chain's tag (setsid children left the group)
            ours = {pid for pid, _ in P.group_members(c["pid"])} | {c["pid"], os.getpid()} | set(self.tagged_procs())
            self.noise.tick(time.time(), self.need_gpus(st) or self.gpus, self.gpu, self.gpu_apps, self.gpu_err,
                            self.load is not None, ours, all_cards=[g.get("index") for g in self.gpu])
        except Exception as e:     # the noise floor only records: it must never break the chain
            self.info("noise_err", "noise floor: %r" % e)

    def noise_flush(self):
        if self.noise:
            try:
                self.noise.flush(time.time())
            except Exception as e:
                self.info("noise_err", "noise floor: %r" % e)

    def record_members(self, c):
        """Keep pids/<step>.members = 'pid start' of every live process in the step's group, so that a restarted
        watchdog can recognise children that outlived the group leader."""
        mem = sorted(P.group_members(c["pid"]))
        if mem and mem != c.get("members"):
            c["members"] = mem
            self.put(os.path.join(self.home, "pids", "%s.members" % c["name"]), "".join("%d %s\n" % m for m in mem))

    def orphans(self, name, pgid, leader_start):
        """Group leader gone: live members of its group that are provably ours (recorded in .members with the same
        start time, or started no earlier than the leader in that same group). A PID still used as a process group
        id is never handed out again, so such members cannot belong to a reused PID."""
        live = set()
        try:
            with open(os.path.join(self.home, "pids", "%s.members" % name)) as f:
                rec = [ln.split() for ln in f if ln.strip()]
        except OSError:
            rec = []
        now = dict(P.group_members(pgid))
        for r in rec:
            try:
                pid, stt = int(r[0]), r[1]
            except (ValueError, IndexError):
                continue
            if now.get(pid) == stt:
                live.add(pid)
        try:
            ls = int(leader_start)
            live |= {pid for pid, stt in now.items() if int(stt) >= ls}
        except (TypeError, ValueError):
            pass
        return sorted(live)

    def try_adopt(self, i, st, log):
        """Watchdog restarted: a live process from the PID file is adopted if PID AND start time match.
        -> (mode, cmd, done_flag, log, tryno) of the try it belongs to, or None."""
        name = st["name"]
        pidf = os.path.join(self.home, "pids", "%s.pid" % name)
        if not os.path.exists(pidf):
            return None
        try:
            with open(pidf) as fh:
                f = fh.read().split()
            old, old_st = int(f[0]), (f[1] if len(f) > 1 else None)
            mode = f[2] if len(f) > 2 and f[2] in ("main", "crash_retry", "fallback", "first_episode") else "main"
            tryno = int(f[3]) if len(f) > 3 else 1
        except (ValueError, IndexError, OSError):
            return None
        if not old or not old_st or old_st == "None":
            return None
        orph = []
        if P.pid_alive(old):
            if P.proc_start(old) != old_st:      # PID reused by another process: not ours
                return None
        else:                                    # leader gone: are children of its group still running?
            orph = self.orphans(name, old, old_st)
            if not orph:
                return None
        fb = st.get("fallback") or {}
        if mode == "fallback" and fb:
            cmd, dflag, lg = fb["cmd"], fb.get("done", st["done"]), fb.get("log", log)
        elif mode == "first_episode" and self.fe and self.fe.get("cmd"):
            cmd, dflag, lg = self.fe["cmd"], st["done"], log
        else:
            cmd, dflag, lg = st["cmd"], st["done"], log
        try:
            t0 = os.path.getmtime(pidf)
        except OSError:
            t0 = time.time()
        self.cur = {"i": i, "name": name, "pid": old, "proc": None, "log": lg, "t0": t0, "try": tryno, "mode": mode,
                    "adopted": True, "idle_since": None, "stale_alerted": False, "pidf": pidf}
        self.state = "running"
        what = self.T("adopt_orphans_what", pid=old, pids=" ".join(map(str, orph))) if orph else self.T("adopt_what", pid=old)
        self.alert("⚠️", "adopt", what, self.T("adopt_did"), self.T("adopt_todo"), os.path.join(self.home, "watchdog.out"), step=name)
        if not self.is_intake and IN.required(self.cfg):
            why = self.intake_block or IN.admission(self.cfg, self.plan, self.home_root)
            if why:      # keep the live process, start nothing new
                self.intake_block = why
                self.intake_status = {"state": "refused", "why": why}
                self.alert("⚠️", "intake_invalid", self.T("intake_invalid_what", why=why), self.T("intake_invalid_did"),
                           self.T("intake_invalid_todo"), IN.cred_path(self.home_root), step=name)
        return mode, cmd, dflag, lg, tryno

    # ---------------- first-episode gate
    def fe_waiting(self, st):
        return bool(self.fe_status) and self.fe_status["state"] == "waiting" and st["name"] == self.fe["step"]

    def fe_tick(self, c, final=False):
        """Check the readout file while the gated step runs (final=True: the step has ended). -> ok | wait | bad."""
        state, why = FE.check(self.fe["file"], self.cfg)
        if state == "ok":
            self.fe_status.update(state="ok", why=None)
            self.info("first_episode_ok", self.T("info_fe_ok", file=self.fe["file"]))
            return "ok"
        late = time.time() - c["t0"] > self.fe["wait_min"] * 60
        if state == "bad" or final or late:
            if state == "missing" and not c["t0"]:      # step skipped on its done flag, readout never written
                why = self.T("fe_missing_done", file=self.fe["file"])
            elif state == "missing":
                why = self.T("fe_missing", file=self.fe["file"], m=(time.time() - c["t0"]) / 60)
            self.fe_status.update(state="bad", why=why)
            return "bad"
        return "wait"      # not there yet, or half written: look again next tick

    def run_first_episode(self, i, st, log, adopted):
        """Run first_episode.cmd (only the first episode) and check its readout before the step's own cmd may start.
        -> "ok" | "bad" | "stopped". A readout already complete (restart) is not run again."""
        name = st["name"]
        state, why = FE.check(self.fe["file"], self.cfg)
        if state == "ok" and not adopted:
            self.fe_status.update(state="ok", why=None)
            self.info("first_episode_ok", self.T("info_fe_ok", file=self.fe["file"]))
            return "ok"
        if state == "bad" and not adopted:       # written once per output dir: running again would not change it
            self.fe_status.update(state="bad", why=why)
            self.fe_fail(name, log)
            return "bad"
        if not adopted:
            if not self.gate(i, st):
                return self.gate_failed(name)
            self.launch(i, self.fe["cmd"], log, "first_episode", 1)
        rc, how = self.wait_step()
        c = self.cur
        self.noise_flush()
        self.put(os.path.join(self.home, "pids", "%s.rc" % name),
                 "%s first_episode%s rc=%s how=%s\n" % (self.iso(time.time()), " adopted" if c.get("adopted") else "", rc, how), "a")
        if how == "stopped":
            self.results[name] = "stopped"
            return "stopped"
        if how == "first_episode_bad" or (self.fe_status["state"] == "waiting" and self.fe_tick(c, final=True) == "bad"):
            self.fe_fail(name, log)
            return "bad"
        return "ok"

    def fe_fail(self, name, lg):
        self.fe_block = True
        self.results[name] = "first_episode_bad"
        self.alert("⛔", "first_episode_bad", self.T("fe_bad_what", why=self.fe_status["why"], file=self.fe["file"]),
                   self.T("fe_bad_did"), self.T("fe_bad_todo"), self.fe["file"], step=name)
        return False

    def run_step(self, i, prev_failed):
        st = self.steps[i]
        name, done = st["name"], st["done"]
        log = st.get("log") or os.path.join(self.home, "logs", name + ".log")
        adopted = self.try_adopt(i, st, log)      # first: our own live process (even if its done flag is already there)
        if self.fe_waiting(st) and self.fe.get("cmd") and (adopted is None or adopted[0] == "first_episode") \
                and not (adopted is None and os.path.exists(done)):
            # the first episode runs as its own command; the step's cmd (the remaining episodes) only after the check
            r = self.run_first_episode(i, st, log, adopted is not None)
            if r != "ok":
                return False
            adopted = None
        if adopted is None:
            if os.path.exists(done):
                if self.fe_waiting(st) and self.fe_tick({"t0": 0}, final=True) == "bad":
                    return self.fe_fail(name, log)
                self.results[name] = "ok"
                self.info("skip_done", self.T("info_skip_done", step=name, flag=done))
                return True
            if prev_failed and st.get("needs_ok"):
                self.results[name] = "skip"
                self.alert("⚠️", "skip_upstream", self.T("skip_upstream_what"), self.T("skip_upstream_did"),
                           self.T("skip_upstream_todo"), step=name)
                return False
        crash_rcs = set(int(x) for x in self.opt["crash_rcs"])
        lim = int(st.get("crash_retries", self.opt["crash_retries"]))
        crash_n = 0
        if adopted:
            mode0, cmd0, dflag0, lg0, tryno = adopted
            attempts = [(mode0, cmd0, dflag0, lg0)]
            crash_n = max(0, tryno - 1) if mode0 == "crash_retry" else 0
            tryno -= 1
        else:
            attempts = [("main", st["cmd"], done, log)]
            tryno = 0
        first = True
        while attempts:
            mode, cmd, dflag, lg = attempts.pop(0)
            tryno += 1
            if not (first and adopted):
                if not self.gate(i, st):            # admission / STOP / disk / write / GPU, before every new launch
                    self.gate_failed(name)
                    return False
                self.launch(i, cmd, lg, mode, tryno)
            first = False
            rc, how = self.wait_step()
            # The step is over; nothing of ours may still run while we judge it or start anything
            # else. This is the boundary case the chain-end sweep cannot cover:
            # a step that setsid's a child and exits leaves it computing next to the next step.
            left = self.sweep(name, self.T("residue_step_end"))
            if left:
                self.residue_block = True
                self.results[name] = "fail"
                self.alert("⛔", "residue_stuck", self.T("residue_stuck_what", step=name, n=len(left),
                                                         pids=", ".join(str(p) for p in left)),
                           self.T("residue_stuck_did"), self.T("residue_stuck_todo"), self.status_path, step=name)
                return False
            c = self.cur
            self.noise_flush()
            has_done = os.path.exists(dflag)
            self.put(os.path.join(self.home, "pids", "%s.rc" % name),
                     "%s try%d %s%s rc=%s how=%s done=%s\n" % (self.iso(time.time()), tryno, mode,
                                                              " adopted" if c.get("adopted") else "", rc, how, has_done), "a")
            self.snapshot(st, "end", tryno)
            if how == "stopped":
                self.results[name] = "stopped"
                return False
            if how == "first_episode_bad" or (self.fe_waiting(st) and self.fe_tick(c, final=True) == "bad"):
                return self.fe_fail(name, lg)       # whatever rc and done flag say: later steps need a good first episode
            if step_succeeded(rc, has_done, how):
                self.results[name] = "ok" if mode != "fallback" else "fallback_ok"
                self.info("step_done", self.T("info_step_done", step=name, mode=self.T("mode_" + ("adopted" if c.get("adopted") else mode)),
                                              rc=rc, m=int(time.time() - c["t0"]) // 60))
                return mode != "fallback"
            # ---- something went wrong
            fb = st.get("fallback")
            fb_txt = self.T("did_fallback", cmd=short(fb["cmd"])) if (fb and mode != "fallback") else None
            crashed = is_crash(how, rc, has_done, crash_rcs)
            if how == "idle_stop":
                what = self.T("idle_stop_what", m=self.opt["idle_min"], util=self.opt["idle_util"])
                did = self.T("idle_stop_did") + ("; " + fb_txt if fb_txt else "")
                kind = "idle_stop"
            elif crashed and mode in ("main", "crash_retry") and not (st.get("no_crash_retry") or st.get("no_retry139")) and crash_n < lim:
                crash_n += 1
                attempts.insert(0, ("crash_retry", cmd, dflag, lg))
                self.alert("⚠️", "rc139", self.T("crash_retry_what", rc=rc), self.T("crash_retry_did", n=crash_n, lim=lim),
                           self.T("crash_retry_todo", lim=lim), lg, step=name)
                continue
            elif crashed and mode == "crash_retry":
                what = self.T("crash_exhausted_what", n=crash_n + 1, rc=rc, m=crash_n)
                did = fb_txt or self.T("did_failed")
                kind = "crash_exhausted"
            elif rc is None:
                what, did, kind = self.T("proc_dead_what"), fb_txt or self.T("did_failed"), "proc_dead"
            elif rc == 0:
                what, did, kind = self.T("no_done_what", flag=dflag), fb_txt or self.T("did_failed"), "no_done"
            elif rc < 0 or rc in (137, 143):
                what, did, kind = self.T("killed_what", rc=rc), fb_txt or self.T("did_failed"), "killed"
            else:
                what, did, kind = self.T("rc_nonzero_what", rc=rc), fb_txt or self.T("did_failed"), "rc_nonzero"
            if fb_txt:
                attempts = [("fallback", fb["cmd"], fb.get("done", dflag), fb.get("log", lg))]
                self.alert("⚠️", kind, what, did, self.T("todo_fallback"), lg, step=name)
                continue
            later = self.T("next_continue") if (i + 1 < len(self.steps) and self.opt["continue_on_fail"]) else self.T("next_stop")
            self.alert("⛔", kind, what + (self.T("was_fallback") if mode == "fallback" else ""), did + "; " + later,
                       self.T("todo_failed"), lg, step=name)
            self.results[name] = "fallback_fail" if mode == "fallback" else "fail"
            return False
        return False

    # ---------------- hook
    def run_hook(self, result):
        cmd = self.opt.get("on_chain_end")
        if not cmd:
            return
        env = dict(os.environ, BOOBOOK_CHAIN=self.chain, BOOBOOK_RESULT=result, BOOBOOK_HOME=self.home)
        try:
            r = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True,
                               timeout=float(self.cfg["watchdog"]["hook_timeout_s"]))
            rc, err = r.returncode, (r.stderr or r.stdout).strip()[-200:]
        except Exception as e:
            rc, err = None, repr(e)
        if rc == 0:
            self.info("hook_ok", self.T("hook_ok"))
        else:
            self.alert("⛔", "hook_fail", self.T("hook_fail_what", rc=rc, err=err), self.T("nothing"),
                       self.T("hook_fail_todo"), step="-")

    # ---------------- main loop
    def keep_previous_end(self, stamp):
        """A restart must not erase how the last run ended. CHAIN_FAIL / ALL_DONE / STOPPED are RENAMED
        (never deleted) to <name>.keep_<stamp>, and the state is remembered in status.json
        (last_end_state / last_end_at / last_end_marker) so the board can still say why the night before stopped.
        STOP is renamed to .old_<stamp> as before (the flag itself means 'do not run')."""
        ended = None
        try:                       # what the previous run's own status.json says it ended with
            with open(self.status_path, encoding="utf-8") as f:
                prev = json.load(f)
            if prev.get("state_code") in ("done", "done_with_failures", "stopped", "watchdog_error"):
                ended = {"state": prev["state_code"], "at": prev.get("heartbeat"), "marker": None}
        except (OSError, ValueError):
            pass
        words = {"STOP": "stopped", "STOP_NEW": "stopped", "STOPPED": "stopped", "ALL_DONE": "done",
                 "CHAIN_FAIL": "done_with_failures"}
        for fl, word in words.items():
            fp = os.path.join(self.home, fl)
            if not os.path.exists(fp):
                continue
            if fl in ("STOP", "STOP_NEW"):
                os.replace(fp, fp + ".old_" + stamp)
                if ended is None:
                    ended = {"state": "stopped", "at": None, "marker": None}
                continue
            keep = fp + ".keep_" + stamp
            n = 1
            while os.path.exists(keep):     # never overwrite a marker kept by an earlier restart
                keep = "%s.keep_%s_%d" % (fp, stamp, n)
                n += 1
            os.replace(fp, keep)
            if ended is None:
                ended = {"state": word, "at": None, "marker": os.path.basename(keep)}
            elif not ended.get("marker"):
                ended["marker"] = os.path.basename(keep)
            self.info("restart_kept", self.T("restart_kept", name=fl, file=os.path.basename(keep)))
        if ended:
            self.last_end = ended

    def run(self):
        lockf = open(os.path.join(self.home, "watchdog.lock"), "w")
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(self.T("already_running", chain=self.chain, home=self.home))
            return 2
        self.put(os.path.join(self.home, "watchdog.pid"), "%d\n" % os.getpid())
        stamp = C.now_dt(self.cfg).strftime("%m%d_%H%M%S")
        self.keep_previous_end(stamp)
        refusal = None
        gated = self.is_intake or IN.required(self.cfg)
        if gated:                     # seen by `start` at once; the fingerprint under the host lock may take minutes
            self.state = "admitting"
            self.write_status()
        # "nothing else runs here" / "the card's credential holds" and registering, under one card-wide lock;
        # registered.pid = this watchdog is registered (an intake counts it as a running chain)
        try:
            with IN.host_lock(self.home_root, float(IN.icfg(self.cfg).get("host_lock_timeout_s", 600))):
                if gated:
                    refusal = self.intake_admit()
                if not refusal or not self.is_intake and self.live_steps():
                    self.state = "registered"
                if not refusal:
                    self.put(os.path.join(self.home, "registered.pid"), "%d\n" % os.getpid())
                self.write_status()
        except TimeoutError as e:
            self.state = "registered"
            if gated:
                refusal = str(e)
        self.write_status()           # register first, before anything that could alert
        self.alert("ℹ️", "register", self.T("register_what", n=len(self.steps), gpus=self.gpus,
                                            plan_end=self.plan.get("plan_end") or self.T("not_set")),
                   self.T("register_did"), self.T("nothing"), self.status_path, step="-")
        note = C.machine_zone_note(self.cfg)
        if note:                      # once per run: this machine's clock is in another zone than the one shown
            self.info("tz_differs", self.T("tz_differs", here=note[0], there=note[1]))
        elif not self.cfg.get("display_tz"):
            self.info("tz_unset", self.T("tz_unset", here=C.now_dt(self.cfg).strftime("%Z %z")))
        if self.fe_refusal:           # a plan without a first-episode readout file starts nothing
            self.state = "done_with_failures"
            self.put(os.path.join(self.home, "CHAIN_FAIL"), json.dumps({"first_episode": self.fe_refusal}) + "\n")
            self.alert("⛔", "first_episode_refused", self.T("fe_refused_what", why=self.fe_refusal),
                       self.T("fe_refused_did"), self.T("fe_refused_todo"), self.plan_path, step="-")
            self.write_status()
            return 2
        if refusal and (self.is_intake or not self.live_steps()):   # nothing of ours alive: start nothing
            self.intake_status = {"state": "refused", "why": refusal}
            self.state = "done_with_failures"
            self.put(os.path.join(self.home, "CHAIN_FAIL"), json.dumps({"intake": refusal}, ensure_ascii=False) + "\n")
            self.alert("⛔", "intake_refused", self.T("intake_refused_what", why=refusal), self.T("intake_refused_did"),
                       self.T("intake_refused_todo"), IN.cred_path(self.home_root), step="-")
            self.write_status()
            return 2
        if refusal:                   # a live process will be adopted (warned there); nothing new starts
            self.intake_block = refusal
        if self.fe_status and self.fe_status["state"] == "exempt":
            self.info("first_episode_exempt", self.T("info_fe_exempt", why=self.fe_status["why"]))
        self.noise_setup()
        signal.signal(signal.SIGTERM, self.on_sigterm)
        prev_failed = False
        outcome = "error"
        try:
            for i in range(len(self.steps)):
                if self.stopping():
                    break
                ok = self.run_step(i, prev_failed)
                r = self.results.get(self.steps[i]["name"])
                if r == "stopped" or self.stopping() or self.intake_block:
                    break
                prev_failed = not ok
                if self.fe_block:            # the first-episode gate holds regardless of continue_on_fail
                    break
                if r in ("fail", "fallback_fail") and not self.opt["continue_on_fail"]:
                    break
            self.cur = None
            self.probe()
            self.sweep(None, self.T("residue_at_end"))     # anything of ours still computing belongs to no step now
            cut = "no_new_after" in self.deadline_hit and any(self.results.get(x["name"]) in (None, "stopped") for x in self.steps)
            if self.stopping() or cut:
                outcome = "stopped"
                self.state = "stopped"
                self.put(os.path.join(self.home, "STOPPED"), self.iso(time.time()) + "\n")
                self.alert("ℹ️", "stopped", self.T("stopped_what"), self.T("stopped_did"), self.T("nothing"),
                           self.status_path, step="-")
            else:
                bad = {k: v for k, v in self.results.items() if v not in ("ok", "fallback_ok")}
                for s in self.steps:          # steps never reached (chain stopped early) count as not done
                    if s["name"] not in self.results:
                        bad[s["name"]] = "not_run"
                fbk = self.fallback_names()
                outcome = "failed" if bad else "done"
                if self.is_intake:        # the credential is settled before the chain's end is announced
                    self.intake_end(outcome)
                    outcome = None
                if not bad:
                    self.state = "done"
                    self.put(os.path.join(self.home, "ALL_DONE"), self.iso(time.time()) + "\n")
                    fb = self.T("all_done_fb", names="、".join(fbk)) if fbk else ""
                    self.alert("⚠️", "all_done_idle", self.T("all_done_what", n=len(self.steps), fb=fb, card=self.card_words()),
                               self.T("all_done_did"), self.T("all_done_todo"), self.status_path, step="-")
                    self.write_status()
                    self.run_hook("all_done")
                else:
                    self.state = "done_with_failures"
                    self.put(os.path.join(self.home, "CHAIN_FAIL"), json.dumps(bad, ensure_ascii=False) + "\n")
                    self.alert("⛔", "chain_end_fail", self.T("chain_fail_what", bad=", ".join("%s=%s" % kv for kv in bad.items()),
                                                              card=self.card_words()),
                               self.T("chain_fail_did"), self.T("chain_fail_todo"), self.status_path, step="-")
                    self.write_status()
                    self.run_hook("chain_fail")
        except Exception as e:
            self.state = "watchdog_error"
            try:
                self.alert("⛔", "watchdog_error", self.T("watchdog_error_what", err=repr(e)), self.T("watchdog_error_did"),
                           self.T("watchdog_error_todo"), os.path.join(self.home, "watchdog.out"))
            except Exception:
                pass
            raise
        finally:
            if self.is_intake and self.intake_fp and outcome:
                try:
                    self.intake_end(outcome)
                except Exception:
                    pass
            if self.noise:
                self.noise.close(time.time())
            self.write_status()
        return 3 if self.io_failed else 0

    # ---------------- intake and noise floor
    def live_steps(self):
        """Steps whose recorded process is still alive (PID and start time match): those are adopted, not refused."""
        return IN.live_step_pids(self.home)

    def intake_admit(self):
        if self.is_intake:
            fp, resumed, why = IN.begin(self.plan, self.cfg, self.home_root)
            if why:
                return why
            self.intake_fp = fp
            self.intake_status = {"state": "pending", "run_id": self.plan["run_id"], "resumed": resumed}
            if resumed:
                self.info("intake_resume", self.T("info_intake_resume", run=self.plan["run_id"]))
            return None
        why = IN.admission(self.cfg, self.plan, self.home_root)
        cred = IN.read_credential(self.home_root) or {}
        self.intake_status = {"state": "refused", "why": why} if why else {"state": "admitted", "run_id": cred.get("run_id")}
        return why

    def intake_end(self, outcome):
        cred = IN.finish(self.plan, self.cfg, self.home_root, outcome, self.intake_fp)
        line = IN.boxes_line(cred)
        self.intake_status = {"state": cred.get("state"), "run_id": cred.get("run_id"), "why": cred.get("why"),
                              "summary": cred.get("summary"), "boxes_line": line}
        self.put(os.path.join(os.path.expanduser(self.plan["intake"]["run_dir"]), "boxes_line.txt"), line + "\n")
        if cred.get("state") == "pass":
            if self.noise:
                eps = [e for e in self.noise.episodes if e["timing"] == "exact" and e["step"] == self.steps[0]["name"]]
                if eps:
                    self.noise.freeze_baseline(eps, "intake:%s" % self.plan["run_id"])
            self.alert("ℹ️", "intake_pass", self.T("intake_pass_what", line=line), self.T("intake_pass_did"),
                       self.T("nothing"), IN.cred_path(self.home_root), step="-")
        else:
            self.alert("⛔", "intake_fail", self.T("intake_fail_what", state=cred.get("state"), line=line),
                       self.T("intake_fail_did", state=cred.get("state")), self.T("intake_fail_todo"),
                       IN.cred_path(self.home_root), step="-")

    def noise_setup(self):
        if not NZ.enabled(self.cfg):
            return
        try:
            if self.is_intake:
                fpd = (self.intake_fp or {}).get("digest") or "nofp"
                pr = IN.protocol(self.cfg)
                k = pr["rounds"] * len(pr["seeds"])
            else:
                cred = IN.read_credential(self.home_root) or {}
                fpd = cred.get("fp_after") if cred.get("state") == "pass" else "nofp:%s" % self.box
                k = None
            key = NZ.baseline_key(fpd, self.plan.get("noise_key") or {"chain": self.chain})
            self.noise = NZ.Tracker(self.cfg, self.chain, self.plan.get("run_id") or self.chain, self.home, self.home_root,
                                    key, k=k, freeze=not self.is_intake)
            self.noise.resume(time.time())
        except Exception as e:
            self.noise = None
            self.info("noise_err", "noise floor off: %r" % e)



# ------------------------------------------------------------------ sub-commands
def chain_home(a, cfg):
    return os.path.join(os.path.expanduser(a.home or os.environ.get("BOOBOOK_HOME") or os.environ.get("WATCH_HOME") or cfg["watch_home"]), a.chain)


def preflight(plan, cfg, home):
    """Before anything is registered: chain dir writable with room to spare, every guarded disk readable. -> reason or None."""
    import tempfile
    try:
        with tempfile.TemporaryFile(dir=home) as f:
            f.write(b"x" * 4096)
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        return t(cfg, "pf_home", home=home, err="%s: %s" % (type(e).__name__, e.strerror or e))
    lim = int(cfg["watchdog"].get("home_min_free_mb") or 0)
    v = P.disks([home])[home]
    if lim and (v.get("free_mb") is None or v["free_mb"] < lim):
        return t(cfg, "pf_home_low", home=home, free=v.get("free_mb"), lim=lim)
    for d, v in P.disks(list(plan.get("disks") or cfg["disks"])).items():
        if v.get("free_mb") is None:
            return t(cfg, "pf_disk", path=d, err=v.get("error"))
    return None


def steps_preflight(plan, cfg, check_done_dir=False):
    """Every step must name itself, say what to run, and say where its done flag is. -> reason naming the
    step, or None. A done flag is required to be an ABSOLUTE path: a relative one is resolved from the
    watchdog's own cwd (never from the step's cwd), so it is never found and every step is judged failed.

    check_done_dir=True (on the machine that runs the chain, at start) also requires the done flag's
    directory to be writable — its nearest existing parent when the step will create it. It is NOT checked
    from the computer that starts the chain: there the paths belong to another machine, so nothing can be
    said about them."""
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        return t(cfg, "pf_steps_missing")
    for i, st in enumerate(steps):
        where = i + 1
        if not isinstance(st, dict):
            return t(cfg, "pf_step_not_object", i=where)
        name = st.get("name")
        if not isinstance(name, str) or not name.strip():
            return t(cfg, "pf_step_name", i=where)
        miss = [k for k in ("name", "cmd", "done") if not str(st.get(k) or "").strip()]
        if miss:
            return t(cfg, "pf_step_keys", i=where, name=name, keys=" / ".join(miss))
        done = os.path.expanduser(str(st["done"]))     # "~/x" is expanded on the machine that runs the step
        if not os.path.isabs(done):
            return t(cfg, "pf_step_done_abs", i=where, name=name, done=done)
        if not check_done_dir:
            continue
        d = os.path.dirname(done)
        while d and not os.path.exists(d) and os.path.dirname(d) != d:
            d = os.path.dirname(d)          # the step may create it: judge the nearest existing parent
        if not os.path.isdir(d):
            return t(cfg, "pf_step_done_dir", i=where, name=name, path=d, err="not a directory")
        if not os.access(d, os.W_OK):
            return t(cfg, "pf_step_done_dir", i=where, name=name, path=d, err="permission denied")
    return None


def cmd_start(a, cfg):
    with open(a.plan, encoding="utf-8") as f:
        plan = json.load(f)
    home = os.path.join(resolve_home(plan, cfg), plan["chain"])
    os.makedirs(home, exist_ok=True)
    lk = open(os.path.join(home, "watchdog.lock"), "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lk, fcntl.LOCK_UN)
    except BlockingIOError:
        print(t(cfg, "already_running", chain=plan["chain"], home=home))
        return 2
    lk.close()
    why = (steps_preflight(plan, cfg, check_done_dir=True) or preflight(plan, cfg, home) or FE.rule(plan, cfg)[1]
           or IN.start_check(plan, cfg, resolve_home(plan, cfg)))
    if why:
        print(t(cfg, "preflight_fail", chain=plan["chain"], why=why))
        return 2
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=pkg_parent + os.pathsep + os.environ.get("PYTHONPATH", ""))
    args = [sys.executable, "-m", "boobook_watch.watchdog"]
    if cfg.get("_path"):            # the same config, explicitly: a "config" key in the plan must not win over it
        env["BOOBOOK_CONFIG"] = cfg["_path"]
        args += ["--config", cfg["_path"]]
    outp = os.path.join(home, "watchdog.out")
    t_start = time.time()
    with open(outp, "a") as out:
        p = subprocess.Popen(args + ["run", os.path.abspath(a.plan)],
                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    wait_s = float(os.environ.get("BOOBOOK_START_WAIT", "20"))
    # the admission (fingerprint under the card lock) may take minutes; while THIS watchdog says "admitting" we
    # keep waiting for its verdict, up to the card lock timeout plus the fingerprint's own timeouts
    admit_s = float(os.environ.get("BOOBOOK_ADMIT_WAIT") or
                    float(IN.icfg(cfg).get("host_lock_timeout_s", 600)) + float(IN.icfg(cfg).get("scan_timeout_s", 300)) + 600)
    sp = os.path.join(home, "status.json")
    admitting = False
    while time.time() - t_start < (admit_s if admitting else wait_s):   # success = THIS watchdog registered
        try:
            with open(sp, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("watchdog_pid") == p.pid:
                if d.get("state") == "done_with_failures":     # refused at admission: report its exit below
                    try:
                        p.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        pass
                elif d.get("state") != "admitting":
                    break
                elif not admitting:
                    admitting = True
                    print(t(cfg, "start_admitting", chain=plan["chain"]))
                    sys.stdout.flush()
        except (OSError, ValueError):
            pass
        rc = p.poll()
        if rc is not None:
            print(t(cfg, "start_failed", chain=plan["chain"], rc=rc, out=outp))
            try:
                with open(outp, encoding="utf-8", errors="replace") as f:
                    print("\n".join(f.read().splitlines()[-5:]))
            except OSError:
                pass
            return 2
        time.sleep(0.1)
    else:
        print(t(cfg, "start_timeout", chain=plan["chain"], s=int(admit_s if admitting else wait_s), out=outp))
        return 2
    print(t(cfg, "started", chain=plan["chain"], pid=p.pid, home=home))
    try:
        with open(os.path.join(home, "events.log"), encoding="utf-8") as f:
            print(f.read().splitlines()[-1].split("\t")[0])
    except Exception:
        pass
    return 0


def mark_expect_stopped(chain, cfg, by=None):
    """A chain stopped by hand is no longer "should be running": where the expect file is on this computer
    (local mode, or the patrol machine), its row's note becomes "[stopped] ..." so the patrol stops reporting it.
    On a GPU machine without the expect file nothing is written; the patrol then reads the STOP / STOPPED flag."""
    path = (cfg.get("patrol") or {}).get("expect_file")
    if not path or not os.path.exists(path):
        return "missing"
    from . import up as U
    note = "%s %s" % (U.STOPPED, t(cfg, "exp_stopped", when=C.hm(time.time(), cfg), by=by or "?"))
    r = U.update_expect(cfg, None, chain, note=note)
    if r == "updated":
        print(t(cfg, "stop_expect_marked", chain=chain))
    return r


def cmd_stop(a, cfg):
    home = chain_home(a, cfg)
    with open(os.path.join(home, "STOP"), "w") as f:
        f.write("stop by %s %s\n" % (a.by or "?", C.iso(time.time(), cfg)))
    mark_expect_stopped(a.chain, cfg, a.by)
    try:
        with open(os.path.join(home, "watchdog.pid")) as f:
            wpid = int(f.read().strip())
    except (OSError, ValueError):
        wpid = 0
    if wpid and P.pid_alive(wpid):
        print(t(cfg, "stop_written", pid=wpid))
        return 0
    print(t(cfg, "stop_direct"))
    for pf in glob.glob(os.path.join(home, "pids", "*.pid")):
        try:
            with open(pf) as fh:
                f = fh.read().split()
            pid = int(f[0])
            if P.pid_alive(pid) and len(f) > 1 and P.proc_start(pid) == f[1]:   # never signal a reused PID
                os.killpg(pid, signal.SIGTERM)
                print(t(cfg, "stop_one", name=os.path.basename(pf), pid=pid))
        except (OSError, ValueError):
            pass
    return 0


def cmd_ack(a, cfg):
    home = chain_home(a, cfg)
    now = time.time()
    j = {"ts": C.iso(now, cfg), "epoch": int(now), "level": "ACK", "kind": "ack", "by": a.by, "note": a.note}
    with open(os.path.join(home, "events.log"), "a", encoding="utf-8") as f:
        f.write("%s · ACK · %s\t%s\n" % (C.hm(now, cfg), t(cfg, "ack_line", by=a.by, note=a.note), json.dumps(j, ensure_ascii=False)))
    print(t(cfg, "ack_written"))
    return 0


def cmd_show(a, cfg):
    with open(os.path.join(chain_home(a, cfg), "status.json"), encoding="utf-8") as f:
        s = json.load(f)
    print(t(cfg, "show_line", host=s["box"], chain=s["chain"], state=s.get("state_text") or s["state"], i=s.get("step_index"),
            n=s["steps_total"], step=s.get("step"), prog=s.get("progress"), eta=s.get("eta"), plan_end=s.get("plan_end"),
            hb=s["heartbeat"]))
    la = s.get("last_alert")
    if la:
        print(t(cfg, "show_last", level=la["level"], text=la["text"], n=la.get("repeat", 1)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-box", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)
    for n in ("start", "run"):
        x = sp.add_parser(n)
        x.add_argument("plan")
    for n in ("stop", "ack", "show"):
        x = sp.add_parser(n)
        x.add_argument("--chain", required=True)
        x.add_argument("--home")
        x.add_argument("--by")
        if n == "ack":
            x.add_argument("--note", required=True)
    a = ap.parse_args(argv)
    if a.cmd in ("start", "run"):
        with open(a.plan, encoding="utf-8") as f:
            cfg = C.load(a.config or json.load(f).get("config"))
    else:
        cfg = C.load(a.config)
    if a.cmd == "run":
        return Watchdog(a.plan, cfg).run()
    return {"start": cmd_start, "stop": cmd_stop, "ack": cmd_ack, "show": cmd_show}[a.cmd](a, cfg)


if __name__ == "__main__":
    sys.exit(main())
