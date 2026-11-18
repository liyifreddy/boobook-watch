# -*- coding: utf-8 -*-
"""Read-only probe: what is this machine doing right now?

Two ways to run it:
  * standalone, sent over ssh stdin:  ssh HOST python3 - [--cpu-sample S] [--gpu-backend B] [--own-users u1,u2] DIR...
    (local patrol), or installed at a fixed path behind a restricted key (relay patrol);
  * imported by the watchdog / snapshot tool for the same read-only helpers.
It must stay self-contained (standard library only, no package imports).

READ-ONLY BY DESIGN: it reads files, stat()s, reads /proc and runs `nvidia-smi` query commands.
It never writes, never deletes, never signals (os.kill only with signal 0), never starts anything
else. tests/test_probe_readonly.py enforces this both by running it on a fake tree and by
scanning this source.

Output (stdout, one JSON object): clock, host name, GPUs, GPU processes, disks, load, CPU users,
which processes are ours (started by a watchdog chain) and which are not, and every chain found
under the given watchdog directories (status.json, events tail, liveness, log age, final flags).
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import time

ALLOWED_CMDS = ("nvidia-smi",)
FLAGS = ("ALL_DONE", "CHAIN_FAIL", "STOPPED", "DISK_LOW", "STOP")


def _read(path, binary=False):
    with open(path, "rb" if binary else "r") as f:
        return f.read()


def run_query(args, timeout=30):
    """Run one whitelisted query command. -> stdout, or None if the command is missing / failed."""
    if args[0] not in ALLOWED_CMDS:
        raise ValueError("probe may only run %s" % (ALLOWED_CMDS,))
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


# ------------------------------------------------------------------ processes
def proc_stat(pid):
    """-> fields after the command name in /proc/<pid>/stat (state, ppid, pgrp, ...), or None."""
    try:
        return _read("/proc/%d/stat" % int(pid)).rsplit(")", 1)[1].split()
    except (OSError, IndexError, ValueError):
        return None


def proc_start(pid):
    """Start time in clock ticks since boot. A PID whose start time differs is a different process (PID reuse)."""
    f = proc_stat(pid)
    return f[19] if f and len(f) > 19 else None


def pid_alive(pid):
    if not pid:
        return None
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (ValueError, OverflowError):
        return False
    f = proc_stat(pid)
    if f is None:
        return os.path.isdir("/proc/%d" % int(pid)) or not os.path.isdir("/proc/self")  # no /proc (macOS): trust kill(0)
    return f[0] != "Z"   # zombie counts as dead


def group_members(pgid):
    """Live (non-zombie) processes whose process group is pgid -> [(pid, start_ticks)]. Read-only (/proc)."""
    out = []
    for p in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(p))
        except ValueError:
            continue
        f = proc_stat(pid)
        if f and len(f) > 19 and f[2] == str(int(pgid)) and f[0] != "Z":
            out.append((pid, f[19]))
    return out


def group_alive(pgid):
    """The process group still has a live member (leader or a child that outlived it). A reused leader PID in
    another group does not count. Without /proc (macOS) only the leader can be checked."""
    if not os.path.isdir("/proc/self"):
        return bool(pid_alive(pgid))
    return bool(group_members(pgid))


def cmdline(pid, n=160):
    try:
        return _read("/proc/%d/cmdline" % int(pid), True).replace(b"\0", b" ").decode("utf-8", "replace").strip()[:n]
    except Exception:
        return ""


def user_of(uid):
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except Exception:
        return str(uid)


def _cpu_ticks():
    out = {}
    for p in glob.glob("/proc/[0-9]*"):
        pid = int(os.path.basename(p))
        f = proc_stat(pid)
        if not f or len(f) < 20:
            continue
        try:
            uid = os.stat(p).st_uid
        except OSError:
            continue
        out[pid] = {"pgrp": int(f[2]), "ticks": int(f[11]) + int(f[12]), "uid": uid, "start": f[19]}
    return out


def our_groups(homes):
    """Process groups started by watchdog chains under these dirs (PID file = 'pid start_ticks'), plus watchdog PIDs."""
    groups, watchdogs = set(), set()
    for home in homes:
        for pf in glob.glob(os.path.join(home, "*", "pids", "*.pid")):
            try:
                f = _read(pf).split()
                pid = int(f[0])
            except (OSError, ValueError, IndexError):
                continue
            if len(f) > 1 and proc_start(pid) == f[1]:
                groups.add(pid)
        for wf in glob.glob(os.path.join(home, "*", "watchdog.pid")):
            try:
                watchdogs.add(int(_read(wf).split()[0]))
            except (OSError, ValueError, IndexError):
                pass
    return groups, watchdogs


def processes(homes, own_users=(), sample_s=1.0, top=8):
    """CPU users over a short window, split into ours / others. sample_s=0 skips CPU sampling."""
    groups, watchdogs = our_groups(homes)
    a = _cpu_ticks()
    if sample_s and sample_s > 0:
        time.sleep(sample_s)
        b = _cpu_ticks()
        clk = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    else:
        b, clk = a, 100
    rows = []
    me = os.getpid()
    for pid, x in b.items():
        if pid == me:
            continue
        prev = a.get(pid)
        pct = None
        if sample_s and prev and prev["start"] == x["start"]:
            pct = round((x["ticks"] - prev["ticks"]) / (sample_s * clk) * 100, 1)
        user = user_of(x["uid"])
        ours = x["pgrp"] in groups or pid in watchdogs or user in own_users
        rows.append({"pid": pid, "user": user, "cpu_pct": pct, "ours": ours, "pgrp": x["pgrp"]})
    busy = sorted([r for r in rows if r["cpu_pct"]], key=lambda r: -r["cpu_pct"])
    for r in busy[:top]:
        r["cmd"] = cmdline(r["pid"], 120)
    others = [r for r in rows if not r["ours"]]
    return {
        "sampled_s": sample_s,
        "ours_pgids": sorted(groups),
        "cpu_pct_ours": round(sum(r["cpu_pct"] or 0 for r in rows if r["ours"]), 1),
        "cpu_pct_others": round(sum(r["cpu_pct"] or 0 for r in others), 1),
        "top": busy[:top],
        "pgid_of": {r["pid"]: r["pgrp"] for r in rows},
        "user_of": {r["pid"]: r["user"] for r in rows},
        "own_users": list(own_users),
    }


# ------------------------------------------------------------------ GPU
def gpu_query(backend="auto", fake_file=None):
    """-> (gpus, apps, error). gpus: [{index, util, mem_mb, mem_total_mb}]; apps: [{pid, mem_mb}]."""
    if backend == "none":
        return [], [], None
    if backend == "fake":
        fake_file = fake_file or os.environ.get("BOOBOOK_FAKE_GPU")
        try:
            d = json.loads(_read(fake_file))
            return d.get("gpus", []), d.get("apps", []), None
        except Exception as e:
            return [], [], "fake gpu file unreadable: %r" % e
    if backend == "auto" and not shutil.which("nvidia-smi"):
        return [], [], None
    gpus, apps, err = [], [], None
    uuid_index = {}
    out = run_query(["nvidia-smi", "--query-gpu=index,uuid,utilization.gpu,memory.used,memory.total",
                     "--format=csv,noheader,nounits"])
    if out is None:
        return [], [], "nvidia-smi failed"
    for ln in out.strip().splitlines():
        try:
            f = [x.strip() for x in ln.split(",")]
            i, uuid, u, m, t = f if len(f) == 5 else (f[0], None, f[1], f[2], f[3])   # 4 fields: no uuid column
            gpus.append({"index": int(i), "util": int(u), "mem_mb": int(m), "mem_total_mb": int(t)})
            if uuid:
                uuid_index[uuid] = int(i)
        except ValueError:
            err = ln[:200]
    # gpu_uuid -> index: which card each process is on (the patrol judges "is one of our chains on THIS card")
    out = run_query(["nvidia-smi", "--query-compute-apps=pid,used_memory,gpu_uuid", "--format=csv,noheader,nounits"]) or ""
    for ln in out.strip().splitlines():
        try:
            f = [x.strip() for x in ln.split(",")]
            p, m, uuid = f if len(f) == 3 else (f[0], f[1], None)
            a = {"pid": int(p), "mem_mb": int(m)}
            if uuid in uuid_index:
                a["gpu_index"] = uuid_index[uuid]
            apps.append(a)
        except ValueError:
            pass
    return gpus, apps, err


def env_tags(cap=400):
    """{pid: {"chain": ..., "step": ...}} for processes that carry our launch tags.

    The watchdog puts BOOBOOK_CHAIN / BOOBOOK_STEP into every step's environment, so this finds
    processes of ours wherever they went - including ones that left the process group, and ones
    whose chain directory is already gone (a chain started by hand never has a directory at all).
    Read-only; never a process in state D (that read can block)."""
    out = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    me = os.getpid()
    for d in names:
        if not d.isdigit() or int(d) == me or len(out) >= cap:
            continue
        pid = int(d)
        st = proc_stat(pid)
        if not st or st[0] in ("D", "X", "Z"):
            continue
        try:
            with open("/proc/%d/environ" % pid, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        chain = step = None
        for item in raw.split(b"\0"):
            if item.startswith(b"BOOBOOK_CHAIN="):
                chain = item.split(b"=", 1)[1].decode("utf-8", "replace")
            elif item.startswith(b"BOOBOOK_STEP="):
                step = item.split(b"=", 1)[1].decode("utf-8", "replace")
        if chain:
            out[pid] = {"chain": chain, "step": step}
    return out


def label_apps(apps, procs, tags=None):
    """GPU processes: visible here + ours / visible + not ours / not visible (other container or host namespace)."""
    pg = procs.get("pgid_of", {}) if procs else {}
    ours = set(procs.get("ours_pgids", [])) if procs else set()
    tags = tags or {}
    our_users = set(procs.get("own_users", [])) if procs else set()
    for a in apps:
        pid = a.get("pid")
        a["visible"] = pid in pg
        a["ours"] = bool(a["visible"] and pg.get(pid) in ours)
        if pid in tags:                       # a step of a chain: name it, even if it left the group
            a["chain"] = tags[pid]["chain"]
            a["step"] = tags[pid]["step"]
            a["ours"] = True
        elif a["visible"]:
            a["user"] = procs.get("user_of", {}).get(pid)
            a["ours_by_user"] = bool(a["user"] in our_users) if our_users else False
        if a["visible"] and "cmd" not in a:
            a["cmd"] = cmdline(pid)
    return apps


# ------------------------------------------------------------------ machine
def meminfo():
    out = {}
    try:
        for ln in _read("/proc/meminfo").splitlines():
            k, v = ln.split(":", 1)
            if k in ("MemTotal", "MemAvailable"):
                out[k] = int(v.split()[0]) // 1024
    except (OSError, ValueError):
        pass
    return {"total_mb": out.get("MemTotal"), "available_mb": out.get("MemAvailable")}


def disks(paths):
    """-> {path: {free_mb, total_mb}} or {path: {error}} when the path cannot be read (never silently left out)."""
    out = {}
    for d in paths:
        try:
            u = shutil.disk_usage(d)
            out[d] = {"free_mb": u.free // 1048576, "total_mb": u.total // 1048576}
        except OSError as e:
            out[d] = {"free_mb": None, "error": "%s: %s" % (type(e).__name__, e.strerror or e)}
    return out


def largest_dirs(path, top=5, budget_s=10.0):
    """Biggest directories directly under path (same filesystem), read-only (scandir + lstat only; reports, never deletes).
    -> {"top": [{"dir", "mb"}], "partial": bool}. partial = the time budget ran out, sizes are lower bounds."""
    t_end = time.time() + budget_s
    try:
        dev = os.lstat(path).st_dev
        kids = [e for e in os.scandir(path) if e.is_dir(follow_symlinks=False)]
    except OSError as e:
        return {"top": [], "partial": True, "error": "%s" % e}
    partial = False
    sizes = []
    for k in kids:
        total, stack = 0, [k.path]
        while stack:
            if time.time() > t_end:
                partial = True
                break
            d = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_dev != dev:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    else:
                        total += st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
        sizes.append({"dir": k.path, "mb": total // 1048576})
        if partial:
            break
    sizes.sort(key=lambda x: -x["mb"])
    return {"top": sizes[:top], "partial": partial}


def clock_zone():
    """This machine's own clock zone (for a one-time 'machine differs from display_tz' note)."""
    lt = time.localtime()
    return {"name": lt.tm_zone, "offset_s": lt.tm_gmtoff}


def hostname():
    try:
        return _read("/etc/hostname").strip()
    except OSError:
        import socket
        return socket.gethostname()


def contention(snap, other_gpu_mem_mb=1000, other_cpu_pct=100, load_per_cpu=1.0):
    """-> list of reasons why readings taken now may be affected by load that is not ours (empty = none seen)."""
    why = []
    # only processes we can see on this machine and know are not ours; a PID we cannot match (containers report
    # host PIDs) is "unidentified", not someone else's: the patrol reports it only when none of our chains runs
    other_mem = sum(a.get("mem_mb", 0) for a in snap.get("gpu_apps", []) if a.get("visible") and not a.get("ours"))
    if other_mem > other_gpu_mem_mb:
        why.append(("gpu", {"mem": other_mem / 1024}))
    pr = snap.get("procs") or {}
    if (pr.get("cpu_pct_others") or 0) > other_cpu_pct:
        why.append(("cpu", {"pct": pr["cpu_pct_others"]}))
    la, n = snap.get("loadavg"), snap.get("ncpu")
    if la and n and la[0] / n > load_per_cpu:
        why.append(("load", {"load": la[0], "ncpu": n}))
    return why


def host_snapshot(homes=(), disk_paths=(), gpu_backend="auto", gpu_fake=None, own_users=(), sample_s=1.0):
    gpus, apps, gerr = gpu_query(gpu_backend, gpu_fake)
    procs = processes(homes, own_users, sample_s)
    tags = env_tags()
    try:
        la = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        la = None
    snap = {"now": int(time.time()), "host": hostname(), "gpu": gpus,
            "gpu_apps": label_apps(apps, procs, tags),
            # memory in use but no process listed: WSL / containers cannot list GPU processes
            "apps_visible": not (gpus and not apps and any(int(g.get("mem_mb") or 0) > 0 for g in gpus)),
            "tagged": [dict(pid=k, **v) for k, v in sorted(tags.items())],
            "loadavg": la, "ncpu": os.cpu_count(), "mem": meminfo(), "disk": disks(disk_paths), "procs": procs,
            "clock_zone": clock_zone()}
    if gerr:
        snap["gpu_err"] = gerr
    procs.pop("pgid_of", None)
    return snap


# ------------------------------------------------------------------ chains
def chains(homes):
    out, seen = [], set()
    for home in homes:
        for sp in sorted(glob.glob(os.path.join(home, "*", "status.json"))):
            cdir = os.path.dirname(sp)
            if cdir in seen:
                continue
            seen.add(cdir)
            c = {"dir": cdir}
            try:
                c["status"] = json.loads(_read(sp))
            except Exception as e:
                c["status_err"] = repr(e)
                out.append(c)
                continue
            s = c["status"]
            c["status_mtime"] = int(os.path.getmtime(sp))
            c["watchdog_alive"] = pid_alive(s.get("watchdog_pid"))
            c["step_alive"] = pid_alive(s.get("step_pid"))
            lg = s.get("step_log")
            try:
                c["log_age_s"] = int(time.time() - os.path.getmtime(lg)) if lg else None
            except OSError:
                c["log_age_s"] = "missing"
            c["flags"] = [f for f in FLAGS if os.path.exists(os.path.join(cdir, f))]
            ev = []
            try:
                with open(os.path.join(cdir, "events.log"), "rb") as f:
                    f.seek(0, 2)
                    f.seek(max(0, f.tell() - 200000))
                    lines = f.read().decode("utf-8", "replace").splitlines()
                for ln in lines:
                    if "\t" in ln:
                        try:
                            ev.append(json.loads(ln.rsplit("\t", 1)[1]))
                        except ValueError:
                            pass
            except OSError:
                c["events_err"] = "events.log unreadable"
            c["events"] = ev[-400:]
            out.append(c)
    return out


def group_ticks(ticks, pgid):
    return sum(x["ticks"] for x in ticks.values() if x["pgrp"] == pgid)


def stuck_cpu(chs, sample_s):
    """For each running chain: CPU ticks its step's process group used in sample_s seconds (0 = did not move)."""
    want = [c for c in chs if (c.get("status") or {}).get("step_pid") and c.get("step_alive")]
    if not want or sample_s <= 0:
        return
    a = _cpu_ticks()
    time.sleep(sample_s)
    b = _cpu_ticks()
    for c in want:
        g = c["status"]["step_pid"]
        c["step_cpu_delta"] = group_ticks(b, g) - group_ticks(a, g)
        c["step_cpu_sample_s"] = sample_s


def out_rate(chs, now=None):
    """Plan "rate": {"glob": "/data/out/*/RC", "window_min": 60} -> c["rate"] = [files in the last window, the one before]."""
    now = now or time.time()
    for c in chs:
        r = (c.get("status") or {}).get("rate")
        if not isinstance(r, dict) or not r.get("glob"):
            continue
        w = float(r.get("window_min") or 60) * 60
        n1 = n2 = 0
        for f in glob.glob(os.path.expanduser(r["glob"]))[:20000]:
            try:
                age = now - os.path.getmtime(f)
            except OSError:
                continue
            if age <= w:
                n1 += 1
            elif age <= 2 * w:
                n2 += 1
        c["rate"] = {"recent": n1, "before": n2, "window_min": int(w // 60)}


def cvd_check(apps):
    """GPU processes visible here: their CUDA_VISIBLE_DEVICES, and whether it leaves out the card they run on.
    Only numeric lists are judged (UUIDs and MIG names are recorded, not judged)."""
    for a in apps:
        pid = a.get("pid")
        if not a.get("visible") or "gpu_index" not in a:
            continue
        try:
            with open("/proc/%d/environ" % pid, "rb") as f:
                env = f.read().split(b"\0")
        except OSError:
            continue
        v = next((x.split(b"=", 1)[1].decode("utf-8", "replace") for x in env if x.startswith(b"CUDA_VISIBLE_DEVICES=")), None)
        if v is None:
            continue
        a["cvd"] = v
        ids = [x.strip() for x in v.split(",") if x.strip()]
        if ids and all(x.isdigit() for x in ids):
            a["cvd_mismatch"] = a["gpu_index"] not in [int(x) for x in ids]


def main(argv):
    stuck_s, rate, cvd = 0.0, False, False
    sample, backend, own, homes, disk_paths, disk_min = 1.0, "auto", [], [], ["/"], {}
    it = iter(argv)
    for a in it:
        if a == "--cpu-sample":
            sample = float(next(it))
        elif a == "--gpu-backend":
            backend = next(it)
        elif a == "--stuck-cpu":       # optional (patrol.stale_needs_cpu): CPU delta of each running step
            stuck_s = float(next(it))
        elif a == "--rate":            # optional (patrol.rate): output files per window
            rate = True
        elif a == "--cvd":             # optional (patrol.cvd_check): CUDA_VISIBLE_DEVICES vs actual card
            cvd = True
        elif a == "--own-users":
            own = [x for x in next(it).split(",") if x]
        elif a == "--disk":            # PATH or PATH=MIN_MB (below MIN_MB: also list the biggest directories)
            d = next(it)
            if "=" in d:
                d, lim = d.rsplit("=", 1)
                try:
                    disk_min[d] = int(lim)
                except ValueError:
                    pass
            disk_paths.append(d)
        else:
            homes.append(os.path.expanduser(a))
    gfake = os.environ.get("BOOBOOK_FAKE_GPU")
    out = host_snapshot(homes, disk_paths, backend, gfake, own, sample)
    for d, lim in disk_min.items():
        v = out["disk"].get(d) or {}
        if v.get("free_mb") is not None and v["free_mb"] < lim:
            v["largest"] = largest_dirs(d, budget_s=5.0)
    out["chains"] = chains(homes)
    if stuck_s:
        stuck_cpu(out["chains"], stuck_s)
    if rate:
        out_rate(out["chains"])
    if cvd:
        cvd_check(out.get("gpu_apps") or [])
    out["probe_version"] = 2
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
