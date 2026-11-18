"""Card intake check: before a card takes ordinary chains it runs one fixed protocol (same expert, same starts,
N rounds) from a fresh directory, and only a passed run whose environment did not change publishes a credential.

Pieces (all used by the watchdog, boobook-up and boobook-intake):
  fingerprint(cfg)        card identity + execution environment + code / assets / config + protocol, or "unknown"
  normalize_freeze(text)  pip freeze -> stable text (package NAME normalized, everything else kept byte for byte)
  scan(spec, forced)      one fingerprint_paths entry -> digest, or None + why (an incomplete scan is unknown)
  judge_readout(path,cfg) structured readout -> pass | fail | void
  credential              <watch_home>/_intake/credential.json, states pending / pass / fail / void, atomic writes
  admission(...)          may a chain start (or a new process launch) on this card now?
  make_plan / is_intake   the only plan of kind "intake" is the one generated from the config's protocol
  host_lock(home)         <watch_home>/_host.lock (flock): "nothing else runs here" + registering, as one step

Config section "intake" (docs/config.md). Nothing here starts processes except the read-only fingerprint commands.
"""
from __future__ import annotations

import contextlib
import fcntl
import fnmatch
import glob
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import time

STATES = ("pending", "pass", "fail", "void")
UNKNOWN = "unknown"

DEFAULT_INCLUDE = ["*.py", "*.pyx", "*.c", "*.cpp", "*.h", "*.cu", "*.so", "*.sh", "*.json", "*.yaml", "*.yml",
                   "*.toml", "*.cfg", "*.ini", "requirements*.txt"]
# excluded before anything is included: run caches, version-control internals, logs / recordings / outputs / temp
DEFAULT_EXCLUDE = ["__pycache__/", "*.pyc", "*.pyo", ".pytest_cache/", "*.egg-info/", "build/", ".git/",
                   "*.log", "runs/", "rec/", "out*/", "tmp/", "logs/", "_intake/"]


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def icfg(cfg):
    return cfg.get("intake") or {}


def intake_dir(home):
    return os.path.join(os.path.expanduser(home), "_intake")


def run_dir(home, run_id):
    return os.path.join(intake_dir(home), "runs", run_id)


# ------------------------------------------------------------------ D1: pip freeze
_NAME = re.compile(r"^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(.*)$", re.S)


def normalize_freeze(text):
    """Blank lines and surrounding spaces dropped; the package NAME field normalized per PEP 503
    (lower case, runs of - _ . become -); lines stably sorted by that name. Version, the URL / file path after
    '@', hashes: kept exactly, case included. Lines that do not start with a name (-e ...) are kept as they are."""
    rows = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = _NAME.match(s)
        if m:
            name = re.sub(r"[-_.]+", "-", m.group(1)).lower()
            rows.append((name, name + m.group(2)))
        else:
            rows.append((s, s))
    rows.sort(key=lambda r: r[0])
    return "\n".join(r[1] for r in rows) + ("\n" if rows else "")


# ------------------------------------------------------------------ D2: code / assets / config
def _match(rel, name, is_dir, pats):
    for p in pats:
        if p.endswith("/"):
            if is_dir and (fnmatch.fnmatch(name, p[:-1]) or ("/" in p[:-1] and fnmatch.fnmatch(rel, p[:-1]))):
                return True
        elif not is_dir and (fnmatch.fnmatch(name, p) or ("/" in p and fnmatch.fnmatch(rel, p))):
            return True
    return False


def _under(path, roots):
    rp = os.path.realpath(path)
    return any(rp == r or rp.startswith(r.rstrip("/") + "/") for r in roots)


def scan(spec, forced=(), extra_exclude=(), deadline=None):
    """One fingerprint_paths entry -> (digest, None) or (None, why).
    spec: {"file": PATH} (one managed file, content) or {"root": DIR, "mode": "content"|"stat", "include": [...],
    "exclude": [...]}. Exclusion wins over inclusion; `forced` directories (the intake run dir, the watchdog dir)
    are always excluded. Anything that cannot be read, or a scan past its deadline, makes the entry unknown."""
    forced = [os.path.realpath(os.path.expanduser(f)) for f in forced if f]
    if "file" in spec:
        p = os.path.expanduser(spec["file"])
        try:
            with open(p, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest(), None
        except OSError as e:
            return None, "%s: %s" % (p, e)
    root = os.path.expanduser(spec.get("root") or "")
    mode = spec.get("mode", "content")
    if mode not in ("content", "stat"):
        return None, "fingerprint_paths: mode must be content or stat, got %r" % mode
    if not os.path.isdir(root):
        return None, "%s is not a readable directory" % root
    inc = spec.get("include") or (DEFAULT_INCLUDE if mode == "content" else ["*"])
    exc = DEFAULT_EXCLUDE + list(spec.get("exclude") or []) + list(extra_exclude or [])
    errors = []
    lines = []
    for dp, dns, fns in os.walk(root, onerror=lambda e: errors.append("%s: %s" % (getattr(e, "filename", "?"), e))):
        if deadline and time.time() > deadline:
            return None, "scan of %s timed out" % root
        reld = os.path.relpath(dp, root)
        keep = []
        for d in sorted(dns):
            rel = os.path.normpath(os.path.join(reld, d))
            full = os.path.join(dp, d)
            if _match(rel, d, True, exc) or _under(full, forced):
                continue
            keep.append(d)
        dns[:] = keep
        for fn in sorted(fns):
            rel = os.path.normpath(os.path.join(reld, fn))
            full = os.path.join(dp, fn)
            if _match(rel, fn, False, exc) or _under(full, forced) or not _match(rel, fn, False, inc):
                continue
            try:
                if mode == "content":
                    with open(full, "rb") as f:
                        h = hashlib.sha256()
                        for chunk in iter(lambda: f.read(1 << 20), b""):
                            h.update(chunk)
                    lines.append("%s\t%s" % (rel, h.hexdigest()))
                else:
                    s = os.stat(full)
                    lines.append("%s\t%d\t%d" % (rel, s.st_size, s.st_mtime_ns))
            except OSError as e:
                errors.append("%s: %s" % (full, e))
    if errors:
        return None, "incomplete scan of %s: %s" % (root, "; ".join(errors[:3]))
    lines.sort()
    return _sha("\n".join(lines)), None


# ------------------------------------------------------------------ the fingerprint
def _sh(cmd, runner, timeout=120):
    try:
        r = runner(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
    except Exception as e:  # noqa: BLE001 - any failure is "unknown"
        return None, repr(e)
    if r.returncode != 0:
        return None, "rc %s: %s" % (r.returncode, (r.stderr or r.stdout or "").strip()[-200:])
    return r.stdout, None


def _with_env(cfg, cmd):
    env_sh = icfg(cfg).get("env_sh")
    return ("source %s >/dev/null 2>&1 && %s" % (shlex.quote(os.path.expanduser(env_sh)), cmd)) if env_sh else cmd


def card_identity(cfg, runner=subprocess.run):
    """[{uuid, driver}] of every card, or (None, why). Aliases and model names are not identity."""
    g = cfg.get("gpu") or {}
    if g.get("backend") == "fake":
        try:
            with open(os.path.expanduser(g.get("fake_file") or ""), encoding="utf-8") as f:
                gpus = json.load(f).get("gpus", [])
        except (OSError, ValueError) as e:
            return None, "fake gpu file: %r" % e
        ids = [{"uuid": x.get("uuid"), "driver": x.get("driver")} for x in gpus]
    elif g.get("backend") == "none":
        return None, "gpu backend none: no card identity"
    else:
        out, why = _sh("nvidia-smi --query-gpu=uuid,driver_version --format=csv,noheader", runner)
        if out is None:
            return None, "nvidia-smi: %s" % why
        ids = []
        for ln in out.strip().splitlines():
            f = [x.strip() for x in ln.split(",")]
            ids.append({"uuid": f[0] if f else None, "driver": f[1] if len(f) > 1 else None})
    if not ids or any(not x["uuid"] or not x["driver"] for x in ids):
        return None, "card uuid / driver not readable"
    return ids, None


def protocol(cfg):
    """What makes two intake runs the same check: commands, starts, rounds, readout command, tools version."""
    c = icfg(cfg)
    return {"collect_cmd": c.get("collect_cmd"), "readout_cmd": c.get("readout_cmd"), "seeds": list(c.get("seeds") or []),
            "rounds": int(c.get("rounds", 3)), "pass_min": None if c.get("pass_min") is None else int(c["pass_min"]), "tools_version": c.get("tools_version"),
            "gpus": list(c.get("gpus", [0]))}


def protocol_digest(cfg):
    return _sha(_canon(protocol(cfg)))


def fingerprint(cfg, runner=subprocess.run, forced_exclude=()):
    """-> {"digest": sha | "unknown", "parts": {...}, "why": [...]}. Any part that cannot be read makes the whole
    fingerprint unknown (refused), never "unchanged"."""
    c = icfg(cfg)
    why, parts = [], {}
    ids, w = card_identity(cfg, runner)
    parts["cards"] = ids
    if w:
        why.append(w)
    if c.get("instance_id_cmd"):
        out, w = _sh(c["instance_id_cmd"], runner)
        parts["instance"] = out.strip() if out and out.strip() else None
        if not parts["instance"]:
            why.append("instance_id_cmd: %s" % (w or "empty"))
    else:
        parts["instance"] = None
        why.append("intake.instance_id_cmd is not set")
    py = c.get("python") or "python3"
    out, w = _sh(_with_env(cfg, "%s -c 'import sys; print(sys.executable); print(sys.version)'" % py), runner)
    parts["python"] = out.strip() if out else None
    if out is None:
        why.append("interpreter: %s" % w)
    out, w = _sh(_with_env(cfg, "%s -m pip freeze" % py), runner, timeout=300)
    parts["pip_freeze"] = _sha(normalize_freeze(out)) if out is not None else None
    if out is None:
        why.append("pip freeze: %s" % w)
    home = os.path.expanduser(cfg.get("watch_home") or "")
    forced = [intake_dir(home), home] + list(forced_exclude)
    deadline = time.time() + float(c.get("scan_timeout_s", 300))
    paths = {}
    for i, spec in enumerate(c.get("fingerprint_paths") or []):
        key = spec.get("file") or spec.get("root") or str(i)
        d, w = scan(spec, forced, c.get("fingerprint_exclude") or (), deadline)
        paths[key] = d
        if d is None:
            why.append(w)
    parts["paths"] = paths
    parts["protocol"] = protocol_digest(cfg)
    digest = UNKNOWN if why else _sha(_canon(parts))
    return {"digest": digest, "parts": parts, "why": why}


# ------------------------------------------------------------------ readout
def judge_readout(path, cfg):
    """-> (state, why, summary). state: pass | fail | void ("void" = the readout itself could not be read)."""
    c = protocol(cfg)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        return "void", "readout unreadable: %s" % e, None
    if not isinstance(d, dict) or not isinstance(d.get("rounds"), list):
        return "void", "readout has no rounds list", None
    want_seeds = sorted(c["seeds"])
    rounds = d["rounds"]
    if len(rounds) != c["rounds"]:
        return "fail", "%d rounds, need exactly %d" % (len(rounds), c["rounds"]), None
    nums = [r.get("round") if isinstance(r, dict) else None for r in rounds]
    if sorted(n for n in nums if isinstance(n, int)) != list(range(1, c["rounds"] + 1)):
        return "fail", "round numbers %s, need 1..%d once each" % (nums, c["rounds"]), None
    passed = total = 0
    for r in rounds:
        eps = r.get("episodes")
        if not isinstance(eps, list):
            return "fail", "round %s has no episodes list" % r.get("round"), None
        seeds = [e.get("seed") if isinstance(e, dict) else None for e in eps]
        if sorted(seeds, key=str) != sorted(want_seeds, key=str):
            return "fail", "round %s starts %s, need exactly %s" % (r.get("round"), seeds, want_seeds), None
        for e in eps:
            rp = e.get("rec_path")
            if e.get("rec_ok") is not True or not isinstance(rp, str) or not rp or (os.path.isabs(rp) and not os.path.exists(rp)):
                return "fail", "round %s seed %s: recording missing or unreadable (%s)" % (r.get("round"), e.get("seed"), rp), None
            if not isinstance(e.get("strict"), bool):
                return "fail", "round %s seed %s: strict is %r (tools could not judge)" % (r.get("round"), e.get("seed"),
                                                                                          e.get("strict")), None
            total += 1
            passed += e["strict"] is True
    tv = d.get("tools_version")
    if not isinstance(tv, str) or not tv.strip():
        return "fail", "tools_version not recorded", None
    if c["tools_version"] and tv != c["tools_version"]:
        return "fail", "tools_version %s, protocol says %s" % (tv, c["tools_version"]), None
    need_total = c["rounds"] * len(want_seeds)
    summary = {"passed": passed, "total": total, "tools_version": tv, "report_path": d.get("report_path")}
    if total != need_total or need_total == 0:
        return "fail", "total %d, need exactly %d" % (total, need_total), summary
    if passed < c["pass_min"]:
        return "fail", "%d/%d passed, need %d" % (passed, total, c["pass_min"]), summary
    return "pass", None, summary


# ------------------------------------------------------------------ credential
def cred_path(home):
    return os.path.join(intake_dir(home), "credential.json")


def read_credential(home):
    """-> dict or None (no credential). An unreadable file is {"state": "unreadable"} (never a pass)."""
    try:
        with open(cred_path(home), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {"state": "unreadable"}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"state": "unreadable"}


def write_credential(home, rec):
    """Atomic: temp file, fsync, rename. rec["state"] in STATES."""
    assert rec.get("state") in STATES, rec
    p = cred_path(home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    rec = dict(rec, written=int(time.time()))
    tmp = "%s.tmp.%d" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    with open(os.path.join(intake_dir(home), "credential.log"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


# ------------------------------------------------------------------ plans
def new_run_id(box, now=None):
    now = now or time.time()
    return "%s_%s_%04x" % (re.sub(r"[^A-Za-z0-9_.-]", "_", box), time.strftime("%m%d_%H%M%S", time.localtime(now)),
                           random.randrange(0x10000))


def _shell_path(p):
    if p.startswith("~/"):
        return '"$HOME"/' + shlex.quote(p[2:])
    return shlex.quote(p)


def make_plan(cfg, box, run_id):
    """The one intake plan for this config and run_id. s1 collects (all rounds), s2 reads out; s2 needs s1."""
    c = protocol(cfg)
    if not c["collect_cmd"] or not c["readout_cmd"] or not c["seeds"]:
        raise ValueError("intake.collect_cmd, intake.readout_cmd and intake.seeds must be set")
    if c["pass_min"] is None:
        raise ValueError("intake.pass_min must be set: how many of rounds x len(seeds) starts must pass "
                         "(there is no default, it depends on your task)")
    rd = os.path.join(cfg["watch_home"], "_intake", "runs", run_id)
    q = _shell_path(rd)
    fill = dict(out=q, run_id=shlex.quote(run_id), seeds=" ".join(shlex.quote(str(s)) for s in c["seeds"]),
                rounds=c["rounds"])
    s1 = c["collect_cmd"].format(**fill)
    s2 = c["readout_cmd"].format(**fill)
    ep = icfg(cfg).get("episodes")
    if ep and ep.get("file"):
        ep = dict(ep, file=ep["file"].format(out=rd, run_id=run_id))
    return {
        "chain": "intake_" + run_id, "kind": "intake", "run_id": run_id, "host": box,
        "owner": icfg(cfg).get("owner") or "boobook-intake",
        "intake": {"protocol": protocol_digest(cfg), "run_dir": rd},
        "continue_on_fail": False, "gpus": c["gpus"],
        "first_episode": {"exempt": "intake check: judged by the intake readout"},
        "noise_key": {"task": "intake", "protocol": protocol_digest(cfg)},
        "steps": [
            {"name": "s1_collect", "cmd": "(%s) && touch %s/s1.done" % (s1, q), "done": os.path.join(rd, "s1.done"),
             "episodes": ep, "out": rd},
            {"name": "s2_readout", "cmd": "(%s) && touch %s/s2.done" % (s2, q), "done": os.path.join(rd, "s2.done"),
             "needs_ok": True, "gpu_check": False},
        ],
    }


def is_intake(plan):
    return plan.get("kind") == "intake"


def check_intake_plan(plan, cfg):
    """A plan of kind intake is accepted only if it is exactly what make_plan gives for its run_id. -> why or None."""
    rid = plan.get("run_id")
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", rid):
        return "intake plan has no valid run_id"
    try:
        want = make_plan(cfg, plan.get("host") or "", rid)
    except ValueError as e:
        return str(e)
    for k in ("chain", "intake", "continue_on_fail", "gpus"):
        if plan.get(k) != want[k]:
            return "intake plan %s differs from the configured protocol" % k
    if [(s.get("name"), s.get("cmd"), s.get("done"), bool(s.get("needs_ok"))) for s in plan.get("steps", [])] != \
            [(s["name"], s["cmd"], s["done"], bool(s.get("needs_ok"))) for s in want["steps"]]:
        return "intake plan steps differ from the configured protocol"
    return None


def readout_file(plan):
    return os.path.join(os.path.expanduser(plan["intake"]["run_dir"]), "readout.json")


# ------------------------------------------------------------------ host lock and "who runs here"
@contextlib.contextmanager
def host_lock(home, timeout=30.0):
    home = os.path.expanduser(home)
    os.makedirs(home, exist_ok=True)
    f = open(os.path.join(home, "_host.lock"), "w")
    end = time.time() + timeout
    try:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > end:
                    raise TimeoutError("host lock %s busy" % f.name)
                time.sleep(0.05)
        yield
    finally:
        f.close()


def _pid_in(path):
    try:
        with open(path) as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def running_chains(home, but=None):
    """Chains registered and alive right now, other than `but`: the watchdog holds its lock AND wrote
    registered.pid (under the host lock) in this same run. A watchdog that holds its lock but has not
    registered yet is the other side of a race and is not counted (it will see us when it registers)."""
    out = []
    for lk in glob.glob(os.path.join(os.path.expanduser(home), "*", "watchdog.lock")):
        d = os.path.dirname(lk)
        name = os.path.basename(d)
        if name == but or name.startswith("_"):
            continue
        reg = _pid_in(os.path.join(d, "registered.pid"))
        if reg is None or reg != _pid_in(os.path.join(d, "watchdog.pid")):
            continue
        try:
            with open(lk, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                except BlockingIOError:
                    out.append(name)
        except OSError:
            continue
    return sorted(out)


# ------------------------------------------------------------------ admission
def required(cfg):
    return bool(icfg(cfg).get("require_intake"))


def admission(cfg, plan, home, fp=None, runner=subprocess.run):
    """May an ordinary chain start / launch a new process on this card now? -> None (yes) or why not.
    An intake plan is judged by check_intake_plan instead. first_episode.exempt never releases admission."""
    if not required(cfg):
        return None
    if is_intake(plan):
        return check_intake_plan(plan, cfg)
    cred = read_credential(home)
    if not cred:
        return "no intake credential on this card (run boobook-intake first)"
    if cred.get("state") != "pass":
        return "intake credential is %s%s" % (cred.get("state"), (" (%s)" % cred["why"]) if cred.get("why") else "")
    fp = fp or fingerprint(cfg, runner)
    if fp["digest"] == UNKNOWN:
        return "fingerprint unknown: %s" % "; ".join(fp["why"][:3])
    if fp["digest"] != cred.get("fp_after"):
        changed = [k for k in sorted(set(fp["parts"]) | set(cred.get("parts") or {}))
                   if (cred.get("parts") or {}).get(k) != fp["parts"].get(k)]
        return "environment changed since intake %s (%s)" % (cred.get("run_id"), ", ".join(changed) or "digest")
    return None


def boxes_line(cred):
    """One line for your machine list (a person records it there; the card only trusts its own credential)."""
    s = cred.get("summary") or {}
    return "intake %s · %s · %s/%s · tools %s · fingerprint %s · %s" % (
        cred.get("run_id"), cred.get("state"), s.get("passed", "-"), s.get("total", "-"), s.get("tools_version", "-"),
        (cred.get("fp_after") or cred.get("fp_before") or "-")[:12], cred.get("why") or "ok")


# ------------------------------------------------------------------ one intake run, begin and end
def start_check(plan, cfg, home, runner=subprocess.run):
    """Cheap check before anything starts (boobook-up, start): -> why not, or None. The watchdog repeats the full
    check under the host lock (begin / admission)."""
    if is_intake(plan):
        why = check_intake_plan(plan, cfg)
        if why:
            return why
        others = running_chains(home, but=plan["chain"])
        if others:
            return "other chains are running on this card: %s" % ", ".join(others)
        cred = read_credential(home) or {}
        rd = os.path.expanduser(plan["intake"]["run_dir"])
        if os.path.exists(rd) and not (cred.get("state") == "pending" and cred.get("run_id") == plan["run_id"]):
            return "intake run dir %s already exists (every intake starts from a fresh dir: make a new plan)" % rd
        return None
    return admission(cfg, plan, home, runner=runner)


def begin(plan, cfg, home, runner=subprocess.run):
    """Under the host lock, as the intake chain registers. -> (fp, resumed, why). why set = refuse to start
    (the credential is then void for this run_id, never a leftover pass)."""
    why = check_intake_plan(plan, cfg)
    if why:
        return None, False, why
    others = running_chains(home, but=plan["chain"])
    if others:
        return None, False, "other chains are running on this card: %s" % ", ".join(others)
    rid = plan["run_id"]
    rd = os.path.expanduser(plan["intake"]["run_dir"])
    cred = read_credential(home) or {}
    fp = fingerprint(cfg, runner)
    base = {"run_id": rid, "run_dir": rd, "protocol": plan["intake"]["protocol"]}
    if cred.get("state") == "pending" and cred.get("run_id") == rid and os.path.isdir(rd):
        if fp["digest"] == UNKNOWN or fp["digest"] != cred.get("fp_before"):
            why = "fingerprint %s at restart (before: %s)" % (
                "unknown" if fp["digest"] == UNKNOWN else "changed", (cred.get("fp_before") or "-")[:12])
            write_credential(home, dict(cred, state="void", why=why))
            return None, False, why
        return fp, True, None
    if os.path.exists(rd):
        why = "intake run dir %s already exists and is not this run's pending intake" % rd
        write_credential(home, dict(base, state="void", why=why, fp_before=None))
        return None, False, why
    if fp["digest"] == UNKNOWN:
        why = "fingerprint unknown: %s" % "; ".join(fp["why"][:3])
        write_credential(home, dict(base, state="void", why=why, fp_before=None))
        return None, False, why
    write_credential(home, dict(base, state="pending", fp_before=fp["digest"], parts=fp["parts"], t_start=int(time.time())))
    os.makedirs(rd)
    return fp, False, None


def finish(plan, cfg, home, outcome, fp_before, runner=subprocess.run):
    """outcome: done | failed | stopped | error. -> the credential written (pass only for a complete, judged run
    whose fingerprint did not change)."""
    rid = plan["run_id"]
    rd = os.path.expanduser(plan["intake"]["run_dir"])
    cur = read_credential(home) or {}
    if cur.get("run_id") != rid or cur.get("state") != "pending":
        return cur        # someone else's credential now (or already settled): leave it
    rec = {"run_id": rid, "run_dir": rd, "protocol": plan["intake"]["protocol"], "fp_before": fp_before["digest"],
           "parts": fp_before["parts"], "t_start": cur.get("t_start"), "t_end": int(time.time()),
           "readout": readout_file(plan)}
    if outcome in ("stopped", "error"):
        return write_credential(home, dict(rec, state="void", why="intake %s before its readout" % outcome))
    if outcome != "done":
        return write_credential(home, dict(rec, state="fail", why="intake steps failed: %s" % outcome))
    state, why, summary = judge_readout(readout_file(plan), cfg)
    rec["summary"] = summary
    if state == "pass":
        fp2 = fingerprint(cfg, runner)
        rec["fp_after"] = fp2["digest"]
        if fp2["digest"] == UNKNOWN:
            state, why = "void", "fingerprint unknown after intake: %s" % "; ".join(fp2["why"][:3])
        elif fp2["digest"] != fp_before["digest"]:
            changed = [k for k in sorted(fp2["parts"]) if fp2["parts"].get(k) != fp_before["parts"].get(k)]
            state, why = "void", "environment changed during intake (%s)" % ", ".join(changed)
    return write_credential(home, dict(rec, state=state, why=why))


# ------------------------------------------------------------------ CLI
def main(argv=None):
    import argparse
    import sys
    from . import config as C
    ap = argparse.ArgumentParser(prog="boobook-intake", description=(
        "plan HOST [--out F]: write a fresh intake plan (then boobook-up HOST F); "
        "check PLAN: may this plan start on this card (run on the card); show: this card's credential and its machine-list line"))
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("plan")
    x.add_argument("host")
    x.add_argument("--out")
    x = sp.add_parser("check")
    x.add_argument("plan")
    sp.add_parser("show")
    sp.add_parser("fingerprint")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    home = os.path.expanduser(cfg["watch_home"])
    if a.cmd == "plan":
        plan = make_plan(cfg, a.host, new_run_id(a.host))
        out = a.out or "%s.json" % plan["chain"]
        with open(out, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        print(out)
        return 0
    if a.cmd == "check":
        with open(a.plan, encoding="utf-8") as f:
            plan = json.load(f)
        why = start_check(plan, cfg, home)
        if why:
            print("⛔ %s: %s" % (plan.get("chain"), why))
            return 2
        print("ok")
        return 0
    if a.cmd == "fingerprint":
        print(json.dumps(fingerprint(cfg), ensure_ascii=False, indent=1))
        return 0
    cred = read_credential(home)
    if not cred:
        print("no intake credential in %s" % intake_dir(home))
        return 1
    print(json.dumps(cred, ensure_ascii=False, indent=1))
    print(boxes_line(cred))
    sys.stdout.flush()
    return 0 if cred.get("state") == "pass" else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
