#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Patrol (layer 2, and the engine of layer 3): visit every machine read-only, compare with what
SHOULD be running, write one board.

  boobook-patrol [--config C] [--hosts a,b] [--home DIR ...] [--out-dir D]

For each host it runs the read-only probe (sent over ssh stdin; nothing is left on the machine),
then judges: unreachable (with the likely reason), watchdog dead or silent, step process gone,
log not moving, disk low, expected chain missing, all GPUs empty while billed, ETA late,
GPU in use without a watchdog, other people's load that may spoil readings, and unacknowledged alerts.

Outputs in out_dir: board.md (overwritten, at most max_lines lines, ⛔ first), last.json (full data
of this round), history/patrol_<date>.jsonl (one line per round, appended; lets you reconstruct
"what was on the machine when run X ran"). Exit code: 0 all fine · 1 something to look at · 2 act now.
It never changes anything on a machine and pushes nothing.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import board as B           # noqa: E402
from . import config as C          # noqa: E402
from . import probe as P           # noqa: E402
from .i18n import LEGACY_DONE_PREFIX, LEGACY_STATE_WORDS, dur, t   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RUNNING = ("registered", "running", "waiting_gpu", "waiting_disk")
ENDED = ("done", "done_with_failures", "stopped")
# status.json written by the v1 watchdog stored display words instead of codes
LEGACY_STATES = LEGACY_STATE_WORDS


def state_code(s):
    if s in LEGACY_STATES:
        return LEGACY_STATES[s]
    if isinstance(s, str) and s.startswith(LEGACY_DONE_PREFIX):
        return "done"
    return s


# ------------------------------------------------------------------ inputs
def read_hosts(cfg):
    """Host aliases to patrol: hosts_cmd output, else hosts_file (alias <TAB> yes/no <TAB> note)."""
    pc = cfg["patrol"]
    hosts = []
    if pc.get("hosts_cmd"):
        r = subprocess.run(["bash", "-c", pc["hosts_cmd"]], capture_output=True, text=True, timeout=60)
        for ln in r.stdout.splitlines():
            h = ln.strip()
            if h and not h.startswith("#") and h not in hosts:
                hosts.append(h)
        return hosts
    try:
        with open(pc["hosts_file"], encoding="utf-8") as f:
            for ln in f:
                if not ln.strip() or ln.lstrip().startswith("#"):
                    continue
                parts = [x.strip() for x in ln.rstrip("\n").split("\t")]
                if parts[0] in ("host", "alias"):
                    continue
                if len(parts) > 1 and parts[1].lower() in ("no", "n", "false", "0", "off"):
                    continue
                if parts[0] not in hosts:
                    hosts.append(parts[0])
    except OSError:
        pass
    return hosts


def stopped_by_hand(e, by_name):
    """`boobook box stop` was used: the expect note says [stopped], or the chain on the machine has STOP / STOPPED."""
    if str(e.get("note") or "").startswith("[stopped]"):
        return True
    return any(f in ("STOP", "STOPPED") for f in (by_name.get(e["chain"]) or {}).get("flags", []))


def read_expect(path, cfg):
    """Which chains should be running. Column order from config, or from a header row naming the columns."""
    cols = list(cfg["patrol"]["expect_columns"])
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                if not ln.strip() or ln.lstrip().startswith("#"):
                    continue
                v = [x.strip() for x in ln.rstrip("\n").split("\t")]
                low = [x.lower() for x in v]
                if ("chain" in low) and ("host" in low or "box" in low):   # header row: it defines the order
                    cols = ["host" if x == "box" else x for x in low]
                    continue
                if low[0] in ("host", "box"):        # a header row with other column names: keep the configured order
                    continue
                v += [""] * (len(cols) - len(v))
                r = dict(zip(cols, v))
                r.setdefault("home", "")
                r["home"] = r.get("home") or cfg["watch_home"]
                for k in ("plan_end", "owner", "note"):
                    r.setdefault(k, "")
                if r.get("host") and r.get("chain"):
                    rows.append(r)
    except OSError:
        pass
    return rows


def conn_kind(text):
    s = (text or "").lower()
    if "permission denied" in s or "publickey" in s:
        return "auth"
    if "host key verification failed" in s or "identification has changed" in s:
        return "hostkey"
    if "connection refused" in s:
        return "refused"
    if "could not resolve" in s or "name or service not known" in s or "nodename nor servname" in s:
        return "dns"
    if "timed out" in s or "timeout" in s:
        return "timeout"
    return "other"


# ------------------------------------------------------------------ probing
def probe_cmd(cfg, host, homes, mode):
    pc = cfg["patrol"]
    ssh = list(pc["ssh"])
    local = host in (pc.get("local_hosts") or ["local"])
    if mode == "relay" and not local:
        if cfg["relay"].get("ssh_config"):
            ssh += ["-F", cfg["relay"]["ssh_config"]]
        return ssh + [host, "probe"] + list(homes)
    args = [sys.executable if local else pc["remote_python"], "-", "--cpu-sample", str(pc["cpu_sample_s"]),
            "--gpu-backend", cfg["gpu"]["backend"]]
    for d, lim in cfg["disks"].items():
        args += ["--disk", "%s=%d" % (d, int(lim))]
    if cfg.get("own_users"):
        args += ["--own-users", ",".join(cfg["own_users"])]
    if pc.get("stale_needs_cpu"):
        args += ["--stuck-cpu", str(pc.get("stale_cpu_sample_s") or 20)]
    if pc.get("rate"):
        args += ["--rate"]
    if pc.get("cvd_check"):
        args += ["--cvd"]
    if local:                       # this computer: the same probe, read from stdin, without ssh
        return args + list(homes)
    return ssh + [host] + args + list(homes)


def probe_host(cfg, host, homes, mode="stdin", runner=subprocess.run):
    """-> (data, err_text, conn_kind)."""
    if host in (cfg["patrol"].get("local_hosts") or ["local"]):
        mode = "stdin"
    cmd = probe_cmd(cfg, host, homes, mode)
    timeout = int(cfg["patrol"]["timeout_s"])
    try:
        if mode == "relay":
            r = runner(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        else:
            with open(os.path.join(HERE, "probe.py"), "rb") as f:
                src = f.read()
            r = runner(cmd, input=src, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "ssh timeout (%d s)" % timeout, "timeout"
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip()[-160:]
        return None, "rc=%d: %s" % (r.returncode, err), conn_kind(err)
    try:
        return json.loads(r.stdout.decode("utf-8")), None, None
    except ValueError:
        return None, "probe output unreadable: %r" % r.stdout[-160:], "other"


# ------------------------------------------------------------------ judging
def judge_host(host, data, err, expects, cfg, kind=None):
    """Pure function: probe data + expectations -> {'stop', 'warn', 'para', 'acks'} (lists of sentences)."""
    T = lambda k, **kw: t(cfg, k, **kw)   # noqa: E731
    hm = lambda ts: C.hm(ts, cfg, "%H:%M")  # noqa: E731
    pc = cfg["patrol"]
    stop, warn, para, acks = [], [], [], []
    res = {"stop": stop, "warn": warn, "para": para, "acks": acks}
    if err:
        k = kind or conn_kind(err)
        stop.append(T("p_unreachable", host=host, kind=T("conn_" + k), err=err, hint=T("hint_" + k)))
        para.append("**%s** · ⛔ %s" % (host, T("conn_" + k)))
        return res
    now = data["now"]
    g = data.get("gpu", [])
    gtxt = ", ".join(T("p_gpu_item", i=x["index"], util=x["util"], mem=round(x["mem_mb"] / 1024)) for x in g) or T("p_no_gpu")
    dtxt = ", ".join(T("p_disk_item", path=d, free=v["free_mb"] / 1024) if v.get("free_mb") is not None
                     else T("p_disk_item_bad", path=d) for d, v in data.get("disk", {}).items())
    para.append(T("p_host_line", host=host, now=hm(now), gpu=gtxt, disk=dtxt))
    if data.get("apps_visible") is False:
        para.append(T("p_apps_hidden", host=host))
    cz = data.get("clock_zone") or {}
    if cfg.get("display_tz") and cz.get("offset_s") is not None and C.to_dt(now, cfg).utcoffset().total_seconds() != cz["offset_s"]:
        para.append(T("p_clock_zone", name=cz.get("name"), off=cz["offset_s"] / 3600, tz=cfg["display_tz"]))
    limits = cfg["disks"]
    for d, v in data.get("disk", {}).items():
        if v.get("free_mb") is None:
            stop.append(T("p_disk_bad", host=host, path=d, err=v.get("error")))
        elif d in limits and v["free_mb"] < limits[d]:
            big = (v.get("largest") or {}).get("top") or []
            bigtxt = ", ".join("%s %.1fG" % (x["dir"], x["mb"] / 1024) for x in big) or T("p_disk_big_unknown")
            stop.append(T("p_disk_low", host=host, path=d, free=v["free_mb"], lim=limits[d]) + " " + T("p_disk_big", big=bigtxt))
    by_name, running_any, owners_running, running_chains = {}, False, set(), []
    for c in data.get("chains", []):
        s = c.get("status")
        if not s:
            stop.append(T("p_status_bad", host=host, dir=c["dir"], err=c.get("status_err")))
            continue
        name = s["chain"]
        by_name[name] = c
        st = state_code(s.get("state_code") or s.get("state"))
        hb_age = now - s.get("heartbeat_epoch", 0)
        tag = "%s/%s" % (host, name)
        line = T("p_chain_line", chain=name, state=s.get("state_text") or s.get("state"))
        if s.get("step"):
            line += T("p_chain_step", i=s.get("step_index"), n=s.get("steps_total"), step=s["step"])
        if s.get("progress"):
            line += T("p_chain_prog", p=s["progress"])
        if s.get("eta_epoch"):
            line += T("p_chain_eta", eta=hm(s["eta_epoch"]))
        if s.get("plan_end_epoch"):
            line += T("p_chain_plan", plan=hm(s["plan_end_epoch"]))
        ev = c.get("events", [])
        last_ack = max([i for i, e in enumerate(ev) if e.get("level") == "ACK"], default=-1)
        un = [e for e in ev[last_ack + 1:] if e.get("level") in ("⛔", "⚠️")]
        last_ok = max([e.get("epoch", 0) for e in ev if e.get("kind") == "disk_ok"], default=0)
        un = [e for e in un if not (e.get("kind") == "disk_low" and e.get("epoch", 0) <= last_ok)]   # disk recovered
        ended = st in ENDED and now - (s.get("heartbeat_epoch") or now) > float(pc.get("ended_grace_min", 60)) * 60
        if st in RUNNING:
            running_any = True
            owners_running.add(s.get("owner") or T("owner_default"))
            running_chains.append((name, s.get("owner") or T("owner_default"), s.get("gpus_watched")))
            if not c.get("watchdog_alive"):
                stop.append(T("p_wd_gone", tag=tag, pid=s.get("watchdog_pid"), step=s.get("step"),
                              hb=hm(s.get("heartbeat_epoch")), dir=c["dir"]))
            elif hb_age > pc["hb_stale_s"]:
                stop.append(T("p_wd_stale", tag=tag, age=dur(cfg, hb_age), dir=c["dir"]))
            if st == "running" and c.get("step_alive") is False and hb_age > 90:
                stop.append(T("p_step_gone", tag=tag, step=s.get("step"), age=dur(cfg, hb_age), log=s.get("step_log")))
            la = c.get("log_age_s")
            if st == "running" and la == "missing":
                stop.append(T("p_log_missing", tag=tag, step=s.get("step"), log=s.get("step_log")))
            elif st == "running" and isinstance(la, int) and la > pc["log_stale_s"]:
                cd = c.get("step_cpu_delta") if pc.get("stale_needs_cpu") else None
                if cd is None:
                    stop.append(T("p_log_stale", tag=tag, step=s.get("step"), age=dur(cfg, la), log=s.get("step_log")))
                elif cd > 0:
                    para.append(T("p_log_quiet_cpu", tag=tag, step=s.get("step"), age=dur(cfg, la)))
                else:
                    stop.append(T("p_log_stuck_cpu", tag=tag, step=s.get("step"), age=dur(cfg, la),
                                  s=c.get("step_cpu_sample_s"), log=s.get("step_log")))
            rt = c.get("rate") if pc.get("rate") else None
            if rt:
                para.append(T("p_rate_line", chain=name, w=rt["window_min"], n1=rt["recent"], n2=rt["before"]))
                if rt["before"] >= 4 and rt["recent"] * 2 < rt["before"]:
                    warn.append(T("p_rate_drop", tag=tag, w=rt["window_min"], n1=rt["recent"], n2=rt["before"]))
            if s.get("eta_epoch") and s.get("plan_end_epoch") and s["eta_epoch"] - s["plan_end_epoch"] > pc["eta_late_s"]:
                warn.append(T("p_eta_late", tag=tag, eta=hm(s["eta_epoch"]), plan=hm(s["plan_end_epoch"]),
                              late=dur(cfg, s["eta_epoch"] - s["plan_end_epoch"]), owner=s.get("owner") or T("owner_default")))
            if st == "waiting_disk" and not any(e.get("kind") == "disk_low" for e in un):
                stop.append(T("p_wait_disk", tag=tag))
            nz = s.get("noise")
            if nz:      # yellow only: the noise floor never stops a chain
                q = T("noise_q_" + ((nz.get("baseline") or {}).get("quality") or "pending"))
                for iv in nz.get("open") or []:
                    warn.append(T("p_noise_yellow", tag=tag, gpu=",".join(str(x) for x in iv.get("gpu") or []) or "?",
                                  why=", ".join(iv.get("reasons") or []), quality=q))
                med = (nz.get("baseline") or {}).get("median_s")
                para.append(T("p_noise_line", quality=q, med=(" %ss" % med) if med is not None else "",
                              sm="ok" if (nz.get("obs") or {}).get("pmon") == "ok" else T("noise_sm_unseen"),
                              unk=nz.get("timing_unknown", 0)))
        if ended and un:    # finished long ago, nobody acknowledged: one ⚠️ that says how to close it, not ⛔ forever
            warn.append(T("p_ended_unacked", tag=tag, end=hm(s.get("heartbeat_epoch")), state=s.get("state_text") or st,
                          n=len(un), owner=s.get("owner") or T("owner_default"), home=os.path.dirname(c["dir"])))
            acks.append("%s (--home %s)" % (name, os.path.dirname(c["dir"])))
            un = []
        for lvl, bucket in (("⛔", stop), ("⚠️", warn)):
            xs = [e for e in un if e.get("level") == lvl]
            if xs:
                e = xs[-1]
                more = T("p_alert_more", n=len(xs) - 1) if len(xs) > 1 else ""
                bucket.append(T("p_alert", t=hm(e.get("epoch")), text=e.get("text", e.get("what")), more=more))
                a = "%s (--home %s)" % (name, os.path.dirname(c["dir"]))
                if a not in acks:       # a chain with both ⛔ and ⚠️ is named once
                    acks.append(a)
        if s.get("last_alert") and s["last_alert"].get("repeat", 1) > 1:
            line += T("p_chain_repeat", n=s["last_alert"]["repeat"])
        para.append(line)
    if pc.get("one_chain_per_host", True) and len(running_chains) > 1:   # one machine, one line of work
        warn.append(T("p_two_chains", host=host, chains=", ".join("%s (%s)" % (n, o) for n, o, _ in running_chains),
                      owner=", ".join(sorted({o for _, o, _ in running_chains}))))
    # only rows that still mean "should be running": not stopped by hand, not marked ended, not ended on the machine
    from . import expect as EX
    expects = [e for e in expects if not stopped_by_hand(e, by_name) and not EX.note_marker(e.get("note"))
               and not (e["chain"] in by_name and EX.chain_ending(by_name[e["chain"]]))]
    for e in expects:   # what should be running
        if e["chain"] not in by_name:
            pe = C.parse_time(e.get("plan_end"), cfg, now)
            owner = e.get("owner") or T("owner_default")
            if pe and pe < now:
                warn.append(T("p_expect_late", host=host, chain=e["chain"], plan=hm(pe), owner=owner, home=e["home"]))
            else:
                stop.append(T("p_expect_missing", host=host, chain=e["chain"], plan=e.get("plan_end") or "?", owner=owner,
                              home=e["home"]))
    idle = [x for x in g if x["util"] < pc["idle_util"] and x["mem_mb"] < pc["idle_mem_mb"]]
    if g and len(idle) == len(g) and not running_any:
        live = [e for e in expects if (C.parse_time(e.get("plan_end"), cfg, now) or 0) > now and e["chain"] in by_name
                and "ALL_DONE" not in by_name[e["chain"]].get("flags", [])]
        if live:
            stop.append(T("p_idle_expected", host=host, chains=", ".join(e["chain"] for e in live),
                          owner=", ".join(sorted({e["owner"] for e in live if e.get("owner")})) or T("owner_default")))
        else:
            warn.append(T("p_idle_billed", host=host))
    apps = data.get("gpu_apps", data.get("apps", []))   # v1 probe called it "apps"
    if apps:
        mem = sum(a.get("mem_mb", 0) for a in apps) / 1024
        para.append(T("p_gpu_apps", n=len(apps), mem=mem, visible=sum(1 for a in apps if a.get("visible"))))
        if not running_any:
            if mem * 1024 > pc["other_gpu_mem_mb"]:
                warn.append(T("p_gpu_unwatched", host=host, n=len(apps), mem=mem))
        else:
            # judged per card: a chain on GPU0 says nothing about memory on GPU1
            cards = [g.get("index") for g in data.get("gpu", []) if g.get("index") is not None]
            watched = set()
            for _, _, g in running_chains:
                watched |= set(cards if g is None else g)      # v1 status without gpus_watched: all cards
            per, unknown = {}, 0
            for a in apps:
                if a.get("ours"):
                    continue
                gi = a.get("gpu_index")
                if gi is None:      # card not known: only "ours" when every card (or the only one) is watched
                    on_ours = (len(cards) <= 1 and bool(watched)) or (bool(cards) and set(cards) <= watched)
                else:
                    on_ours = gi in watched
                if on_ours:
                    if not a.get("visible"):
                        unknown += a.get("mem_mb", 0)
                else:
                    per.setdefault(gi, []).append(a)
            for gi in sorted(per, key=lambda x: (x is None, x)):
                m = sum(a.get("mem_mb", 0) for a in per[gi])
                if m > pc["other_gpu_mem_mb"]:
                    warn.append(T("p_gpu_unwatched_card", host=host, gpu="?" if gi is None else gi, n=len(per[gi]), mem=m / 1024))
            if unknown:
                para.append(T("p_gpu_unidentified", mem=unknown / 1024))
    tagged = data.get("tagged") or []
    if tagged:
        by_chain = {}
        for tg in tagged:
            by_chain.setdefault(tg.get("chain") or "?", []).append(tg)
        for ch, xs in sorted(by_chain.items()):
            pids = ", ".join(str(tg.get("pid")) for tg in xs[:6])
            c = by_name.get(ch)
            if c is None:                     # a chain started by hand (or whose directory was removed)
                stop.append(T("p_bare_chain", host=host, chain=ch, n=len(xs), pids=pids,
                              owner=", ".join(sorted({e.get("owner") for e in expects if e["chain"] == ch and e.get("owner")}))
                              or T("owner_default")))
            elif state_code((c.get("status") or {}).get("state_code") or (c.get("status") or {}).get("state")) in ENDED:
                st_txt = (c.get("status") or {}).get("state_text") or (c.get("status") or {}).get("state")
                stop.append(T("p_residue_ended", host=host, chain=ch, state=st_txt, n=len(xs), pids=pids,
                              owner=(c.get("status") or {}).get("owner") or T("owner_default")))
    for a in (data.get("gpu_apps") or data.get("apps") or []):
        if a.get("ours_by_user") and not a.get("chain"):
            stop.append(T("p_ours_no_watch", host=host, cmd=(a.get("cmd") or "?")[:80], user=a.get("user"),
                          mem=round((a.get("mem_mb") or 0) / 1024, 1)))
    if pc.get("cvd_check"):
        for a in data.get("gpu_apps") or []:
            if a.get("cvd_mismatch"):
                warn.append(T("p_cvd_mismatch", host=host, pid=a.get("pid"), gpu=a.get("gpu_index"), cvd=a.get("cvd"),
                              cmd=(a.get("cmd") or "?")[:60]))
    if data.get("procs") is not None:
        pr = data["procs"]
        top_others = [r for r in pr.get("top", []) if not r.get("ours")][:3]
        others = ", ".join("%s %s%% %s" % (r.get("user"), r.get("cpu_pct"), (r.get("cmd") or "")[:40]) for r in top_others) or "-"
        if data.get("loadavg"):
            para.append(T("p_host_line_load", load1=data["loadavg"][0], ncpu=data.get("ncpu"), others=others))
        if running_any:
            why = P.contention(data, pc["other_gpu_mem_mb"], pc["other_cpu_pct"], pc["load_per_cpu"])
            if why:
                warn.append(T("p_contention", host=host, why="; ".join(T("why_" + k, **v) for k, v in why),
                              owner=", ".join(sorted(owners_running))))
    if not data.get("chains"):
        para.append(T("p_no_chains"))
    if (cfg.get("board") or {}).get("gpu_table"):
        res["cards"] = card_rows(data, running_chains, cfg)
    return res


def bad_gpus(data):
    """Cards the machine's health check marked bad (intake credential "bad_gpus"); [] when there is none."""
    for src in (data, data.get("intake") or {}):
        b = src.get("bad_gpus") if isinstance(src, dict) else None
        if isinstance(b, list):
            return [x for x in b if isinstance(x, int)]
    for c in data.get("chains") or []:
        b = ((c.get("status") or {}).get("intake") or {}).get("bad_gpus")
        if isinstance(b, list):
            return [x for x in b if isinstance(x, int)]
    return []


def card_rows(data, running_chains, cfg):
    """One row per card for the free-card table. Foreign load is found by reconciling memory, not only by the
    process list (which is empty on WSL and in many containers): used - card_floor_mb - listed processes."""
    n, b = cfg.get("noise") or {}, cfg.get("board") or {}
    floor, thr = float(n.get("card_floor_mb", 500)), float(n.get("foreign_mem_mb", 1024))
    busy = float(b.get("busy_util", 10))
    gpus = [g for g in data.get("gpu", []) if g.get("index") is not None]
    apps = data.get("gpu_apps", data.get("apps", [])) or []
    bad = set(bad_gpus(data))
    rows = []
    for g in gpus:
        i = g["index"]
        on = [a for a in apps if a.get("gpu_index") == i or (a.get("gpu_index") is None and len(gpus) == 1)]
        ours = [a for a in on if a.get("ours")]
        names = sorted({"%s/%s" % (a.get("chain"), a.get("step")) if a.get("chain") else "pid %s" % a.get("pid")
                        for a in ours})
        watched = [ch for ch, _, w in running_chains if w is None or i in w]
        names += [ch for ch in watched if not any(x.startswith(ch + "/") for x in names)]
        other_mb = sum(a.get("mem_mb") or 0 for a in on if not a.get("ours") and a.get("visible", True))
        # a PID this machine cannot see (a container is handed the host's PIDs) is "unidentified", not foreign;
        # when one of our chains watches this card it is taken to be our step (as the patrol text says)
        unknown_mb = sum(a.get("mem_mb") or 0 for a in on if not a.get("ours") and not a.get("visible", True))
        if watched:
            unknown_mb = 0
        resid = (g.get("mem_mb") or 0) - floor - sum(a.get("mem_mb") or 0 for a in on)
        foreign, unseen = other_mb, False
        if resid > thr:
            if watched and not ours:
                unseen = True          # our chain is on it but lists nothing: cannot split ours from theirs
            else:
                foreign += resid
        util = g.get("util") or 0
        foreign_util = util > busy and not names
        rows.append({"gpu": i, "util": g.get("util"), "mem_mb": g.get("mem_mb"), "mem_total_mb": g.get("mem_total_mb"),
                     "ours": names, "foreign_mb": round(foreign), "unknown_mb": round(unknown_mb),
                     "foreign_util": foreign_util, "unseen": unseen, "bad": i in bad,
                     "free": not (i in bad or names or foreign > thr or unknown_mb > thr or foreign_util or unseen
                                  or util > busy)})
    return rows


# ------------------------------------------------------------------ one round
def run_round(cfg, hosts=None, extra_homes=(), mode="stdin", runner=subprocess.run, out_dir=None, append_board=False):
    out_dir = out_dir or cfg["patrol"]["out_dir"]
    os.makedirs(os.path.join(out_dir, "history"), exist_ok=True)
    exp = read_expect(cfg["patrol"]["expect_file"], cfg)
    if hosts is None:
        hosts = read_hosts(cfg)
    # the host list is the whole list: hosts that only appear in the expect file are named, never contacted
    skipped = []
    for e in exp:
        if e["host"] not in hosts and e["host"] not in skipped:
            skipped.append(e["host"])
    t0 = time.time()
    rec = {"ts": None, "epoch": int(t0), "mode": mode, "hosts": hosts, "not_patrolled": skipped,
           "stop": [], "warn": [], "paras": [], "acks": [], "raw": {}}
    probes = []
    for h in hosts:
        ex = [e for e in exp if e["host"] == h]
        homes = sorted({cfg["watch_home"], *extra_homes, *[e["home"] for e in ex]})
        data, err, kind = probe_host(cfg, h, homes, mode, runner)
        probes.append((h, data, err, kind, ex))
        rec["raw"][h] = data if data else {"err": err, "kind": kind}
        r = judge_host(h, data, err, ex, cfg, kind)
        rec["stop"] += r["stop"]
        rec["warn"] += r["warn"]
        rec["paras"].append(r["para"])
        rec["acks"] += [a for a in r["acks"] if a not in rec["acks"]]
        if "cards" in r:
            rec.setdefault("cards", []).extend(dict(x, host=h) for x in r["cards"])
    if cfg["patrol"].get("mark_ended"):   # optional: write [done] / [failed] / [stopped] into the expect rows of ended chains
        from . import expect as EX
        try:
            EX.mark_ended(cfg, probes)
        except OSError as e:
            rec["warn"].append(t(cfg, "exp_mark_fail", err=e))
    for h in skipped:
        rec["paras"].append([t(cfg, "p_not_patrolled", host=h,
                               chains=", ".join(e["chain"] for e in exp if e["host"] == h))])
    if mode == "relay":
        hb = local_patrol_age(cfg, t0)
        if hb is not None:
            rec["warn"].insert(0, hb)
    rec["secs"] = int(time.time() - t0)
    rec["ts"] = C.iso(t0, cfg)
    rec["rc"] = 2 if rec["stop"] else (1 if rec["warn"] else 0)
    last = os.path.join(out_dir, "last.json")
    lines = B.render(rec, cfg, full_path=last)
    text = "\n".join(lines).rstrip() + "\n"
    with open(os.path.join(out_dir, "board.md"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(last, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    day = C.to_dt(t0, cfg).strftime("%Y-%m-%d")
    with open(os.path.join(out_dir, "history", "patrol_%s.jsonl" % day), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if mode == "relay":       # the name the relay readers know
        with open(os.path.join(out_dir, "board_latest.md"), "w", encoding="utf-8") as f:
            f.write(text)
    if append_board:
        with open(os.path.join(out_dir, "history", "board_%s.md" % day), "a", encoding="utf-8") as f:
            f.write("\n\n---\n\n<!-- round %s rc=%d -->\n\n" % (rec["ts"], rec["rc"]) + text)
    if mode != "relay":
        push_heartbeat(cfg, out_dir, rec)
    if (cfg.get("steward") or {}).get("enabled"):
        from . import steward
        write_steward_view(cfg, out_dir, rec, probes, skipped, exp)
        steward.kick(cfg, out_dir)
    print(text, end="")
    return rec["rc"]


def write_steward_view(cfg, out_dir, rec, probes, skipped, exp):
    """The board and record handed to an outside agent: same judgement, other processes' command lines removed."""
    from . import steward
    raw = steward.redact(rec["raw"])
    srec = dict(rec, raw=raw, stop=[], warn=[], paras=[], acks=[])
    srec.pop("cards", None)
    for h, data, err, kind, ex in probes:
        r = judge_host(h, steward.redact(data) if data else data, err, ex, cfg, kind)
        srec["stop"] += r["stop"]
        srec["warn"] += r["warn"]
        srec["paras"].append(r["para"])
        srec["acks"] += [a for a in r["acks"] if a not in srec["acks"]]
        if "cards" in r:
            srec.setdefault("cards", []).extend(dict(x, host=h) for x in r["cards"])
    for h in skipped:
        srec["paras"].append([t(cfg, "p_not_patrolled", host=h,
                                chains=", ".join(e["chain"] for e in exp if e["host"] == h))])
    if rec["mode"] == "relay":
        hb = local_patrol_age(cfg, rec["epoch"])
        if hb is not None:
            srec["warn"].insert(0, hb)
    last = os.path.join(out_dir, steward.STEWARD_LAST)
    with open(os.path.join(out_dir, steward.STEWARD_BOARD), "w", encoding="utf-8") as f:
        f.write("\n".join(B.render(srec, cfg, full_path=last)).rstrip() + "\n")
    with open(last, "w", encoding="utf-8") as f:
        json.dump(srec, f, ensure_ascii=False, indent=1)


def push_heartbeat(cfg, out_dir, rec):
    """After a local round: write local_patrol.json and, if patrol.heartbeat_push is set, copy it to the relay,
    so the relay board can say how long the local patrol has not run. Best effort; a failure is printed."""
    hb = os.path.join(out_dir, "local_patrol.json")
    with open(hb, "w", encoding="utf-8") as f:
        json.dump({"epoch": rec["epoch"], "ts": rec["ts"], "rc": rec["rc"], "hosts": len(rec["hosts"])}, f)
    cmd = cfg["patrol"].get("heartbeat_push")
    if not cmd:
        return
    try:
        r = subprocess.run([x.replace("{file}", hb) for x in cmd], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            print("⚠️ heartbeat_push rc=%d: %s" % (r.returncode, (r.stderr or "").strip()[-160:]), file=sys.stderr)
    except Exception as e:
        print("⚠️ heartbeat_push failed: %r" % e, file=sys.stderr)


def local_patrol_age(cfg, now):
    """Relay side: -> a ⚠️ sentence if the local patrol has not run for longer than relay.local_stale_min, else None."""
    rc = cfg["relay"]
    path = rc.get("local_heartbeat_file")
    if not path:
        return None
    lim = float(rc.get("local_stale_min", 60)) * 60
    try:
        with open(path, encoding="utf-8") as f:
            ep = json.load(f)["epoch"]
    except (OSError, ValueError, KeyError, TypeError):
        return t(cfg, "p_local_unknown", path=path)
    if now - ep > lim:
        return t(cfg, "p_local_stale", age=dur(cfg, now - ep), last=C.hm(ep, cfg), lim=int(lim // 60))
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-patrol", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--hosts", help="comma-separated; overrides hosts_file / hosts_cmd")
    ap.add_argument("--home", action="append", default=[], help="extra watchdog directory to scan on every host")
    ap.add_argument("--out-dir")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    if not cfg["patrol"].get("flock"):
        return run_round(cfg, a.hosts.split(",") if a.hosts else None, a.home, "stdin", out_dir=a.out_dir)
    out_dir = a.out_dir or cfg["patrol"]["out_dir"]
    os.makedirs(out_dir, exist_ok=True)
    lock = os.path.join(out_dir, "patrol.lock")
    with open(lock, "w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(t(cfg, "p_flock_busy", lock=lock))
            return 0
        return run_round(cfg, a.hosts.split(",") if a.hosts else None, a.home, "stdin", out_dir=a.out_dir)


if __name__ == "__main__":
    sys.exit(main())
