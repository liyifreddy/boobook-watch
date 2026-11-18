"""Compute noise floor: per-episode timing from the producer, who else is on our cards, a baseline with a quality
label, and yellow intervals ("may be disturbed") written to a sidecar that the readout tools join on episode_id.

Only records, never blocks a chain. Config section "noise" (docs/config.md).

Episode timing comes ONLY from the producer's per-episode JSONL (plan step "episodes": {"file", "id": [fields],
"t_start": field, "t_end": field}). No such record, or a field missing -> timing "unknown"; the poll interval is
never used as a duration and a poll is never split over several episodes.

Per card, every GPU process is one of
  ours             in this chain's process group
  confirmed_other  visible on this machine, not this chain (the same user's other jobs included)
  unknown          PID not visible here (containers report host PIDs)
Ours = this chain's process group plus every process carrying its BOOBOOK_CHAIN tag (setsid children included).
The process list is not enough on its own (WSL and many containers list no GPU process at all), so each watched
card is also reconciled by memory (account()): used - card_floor_mb - memory of every listed process. More than
foreign_mem_mb left over is "foreign" when our step's own processes were listed (or nothing of ours runs there), and
"unseen" when our step runs on the card but none of its processes is listed: we cannot tell ours from theirs, so the
episode is not clean either. pmon is not implemented: its observation is "off", never required.
Each sample records its observation quality (nvidia-smi answered, CPU sampled, pmon); missing = "missing", never 0.

Baseline (per key = fingerprint + plan noise_key): verified = every required observation succeeded during its
episodes, every process was identified, no confirmed_other; limited = something unknown; pending = too few episodes.

Sidecar <step out>/boobook_interference.jsonl (and a copy in the chain dir), v 1, UTC epoch seconds. Records
  episode   {v, type, run, chain, step, phase, attempt, episode_id, gpu, t_start, t_end, dur_s, timing}
  interval  {v, type, id, chain, gpu, t_start, t_end (null = open), reasons, baseline, obs[, closed_by]}
            written when it opens and again when it closes; the last record per id wins
  gap       {v, type, t_start, t_end, why}   the watchdog was not looking (sampling has gaps: short foreign
            loads can be missed)
"""
from __future__ import annotations

import hashlib
import json
import os
import statistics
import time

SIDE = "boobook_interference.jsonl"
V = 1


def ncfg(cfg):
    return cfg.get("noise") or {}


def enabled(cfg):
    return bool(ncfg(cfg).get("enabled"))


# ------------------------------------------------------------------ producer episodes
class EpisodeReader:
    """Incremental reader of the producer's JSONL; only complete lines are read (a buffered half line waits)."""

    def __init__(self, spec, offset=0, sig=None):
        self.spec = spec or {}
        self.offset = offset
        self.sig = sig        # the bytes just before offset: a file that started over no longer has them there

    def read(self):
        f = self.spec.get("file")
        if not f:
            return []
        try:
            with open(os.path.expanduser(f), "rb") as fh:
                if self.offset:
                    back = min(self.offset, 64)
                    fh.seek(self.offset - back)
                    if fh.read(back).decode("latin-1") != self.sig:   # file started over (counter went back):
                        self.offset = 0                               # read it again; the tracker drops what it saw
                fh.seek(self.offset)
                data = fh.read()
        except OSError:
            return []
        end = data.rfind(b"\n")
        if end < 0:
            return []
        chunk, self.offset = data[:end + 1], self.offset + end + 1
        self.sig = chunk[-64:].decode("latin-1") if len(chunk) >= 64 or self.offset == len(chunk) else None
        if self.sig is None:
            with open(os.path.expanduser(f), "rb") as fh:
                fh.seek(self.offset - min(self.offset, 64))
                self.sig = fh.read(min(self.offset, 64)).decode("latin-1")
        out = []
        for ln in chunk.decode("utf-8", "replace").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict):
                out.append(r)
        return out


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def episode_record(rec, spec, ident):
    """One producer record -> sidecar episode record. ident: run, chain, step, phase, attempt, gpu."""
    ids = spec.get("id") or ["episode_file"]
    vals = [rec.get(k) for k in ids]
    eid = "/".join(str(v) for v in vals) if all(v is not None for v in vals) else None
    ts, te = _num(rec.get(spec.get("t_start", "t_start"))), _num(rec.get(spec.get("t_end", "t_end")))
    exact = ts is not None and te is not None and te >= ts
    out = {"v": V, "type": "episode", **ident, "episode_id": eid,
           "t_start": ts if exact else None, "t_end": te if exact else None,
           "dur_s": round(te - ts, 3) if exact else None, "timing": "exact" if exact else "unknown"}
    for k in ("task", "arm", "variant", "seed", "round", "episode_file"):
        if k in rec:
            out[k] = rec[k]
    return out


# ------------------------------------------------------------------ who is on the card
def classify(apps, gpus, our_pids, alive=None, all_cards=None):
    """-> {gpu: {"ours": [...], "confirmed_other": [...], "unknown": [...]}} for the watched gpus.
    A process whose card is not known counts on every watched card (multi-card machine) as what it is."""
    from . import probe as P
    alive = alive or P.pid_alive
    ours = set(our_pids or ())
    per = {g: {"ours": [], "confirmed_other": [], "unknown": []} for g in gpus}
    cards = list(all_cards) if all_cards is not None else list(gpus)
    for a in apps or []:
        gi = a.get("gpu_index")
        if gi is None:
            targets = list(gpus) if len(cards) != 1 else [cards[0]]
        else:
            targets = [gi]
        pid = a.get("pid")
        if pid in ours:
            kind = "ours"
        elif a.get("visible", alive(pid) if isinstance(pid, int) else False):
            kind = "confirmed_other"
        else:
            kind = "unknown"
        item = {"pid": pid, "mem_mb": a.get("mem_mb"), "user": a.get("user"), "cmd": a.get("cmd")}
        if kind == "confirmed_other" and isinstance(pid, int) and not item["cmd"]:
            try:
                item["cmd"] = P.cmdline(pid)
                item["user"] = item["user"] or P.user_of(os.stat("/proc/%d" % pid).st_uid)
            except OSError:
                pass
        for g in targets:
            if g in per:
                per[g][kind].append(item)
    return per


def observe(gpu, gpu_err, cpu_ok, pmon_ok=None):
    """Observation quality of one sample. pmon_ok None = pmon is not sampled at all ("off"), not a failed sample."""
    return {"smi": "ok" if (gpu and not gpu_err) else "missing", "cpu": "ok" if cpu_ok else "missing",
            "pmon": "off" if pmon_ok is None else ("ok" if pmon_ok else "missing")}


def obs_ok(obs, cfg):
    # pmon is only required where it is sampled: "off" (not implemented yet) must not make every baseline limited
    need = ["smi", "cpu"] + (["pmon"] if ncfg(cfg).get("require_pmon") and obs.get("pmon") != "off" else [])
    return all(obs.get(k) == "ok" for k in need)


def account(gpu, per, ours_on, cfg):
    """Reconcile each card's used memory with the processes we can see.
    gpu: nvidia-smi rows; per: classify() result; ours_on: cards where one of our steps runs.
    -> {card: {"state": "clean"|"foreign"|"unseen", "used_mb", "util", "ours_mb", "listed_mb", "residual_mb"}}"""
    n = ncfg(cfg)
    floor = float(n.get("card_floor_mb", 500))
    thr = float(n.get("foreign_mem_mb", 1024))
    rows = {g.get("index"): g for g in gpu or []}
    out = {}
    for g, v in per.items():
        row = rows.get(g)
        if row is None or not isinstance(row.get("mem_mb"), (int, float)):
            out[g] = {"state": "unseen", "why": "no_reading"}
            continue
        ours_mb = sum(a.get("mem_mb") or 0 for a in v["ours"])
        listed = ours_mb + sum(a.get("mem_mb") or 0 for a in v["confirmed_other"] + v["unknown"])
        resid = row["mem_mb"] - floor - listed
        if resid > thr:
            state = "unseen" if (g in ours_on and not v["ours"]) else "foreign"
        elif v["unknown"]:
            state = "unseen"
        else:
            state = "clean"
        out[g] = {"state": state, "used_mb": row["mem_mb"], "util": row.get("util"), "ours_mb": ours_mb,
                  "listed_mb": listed, "residual_mb": round(resid)}
    return out


# ------------------------------------------------------------------ baseline store
def baseline_key(fp_digest, noise_key):
    return hashlib.sha256(json.dumps({"fp": fp_digest, "key": noise_key}, sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()[:24]


def read_store(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_store(path, store):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def episode_quality(ep, samples, cfg):
    """verified | limited | other, from the samples taken while the episode ran (on its cards)."""
    xs = [s for s in samples if ep["t_start"] <= s["t"] <= ep["t_end"]]
    if any(s["other"] for s in xs):
        return "other"
    if not xs or any(not obs_ok(s["obs"], cfg) or s["unknown"] for s in xs):
        return "limited"
    return "verified"


def make_baseline(eps, samples, cfg, source):
    """eps: exact-timed episodes; those with confirmed_other excluded. -> baseline entry (or pending)."""
    q = [(e, episode_quality(e, samples, cfg)) for e in eps]
    use = [(e, k) for e, k in q if k != "other"]
    steps = {e.get("step") for e, _ in use}
    entry = {"id": None, "source": source, "episodes": [e["episode_id"] for e, _ in use], "n": len(use),
             "step": steps.pop() if len(steps) == 1 else None,
             "median_s": round(statistics.median([e["dur_s"] for e, _ in use]), 3) if use else None}
    entry["quality"] = "verified" if use and all(k == "verified" for _, k in use) else "limited"
    entry["id"] = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:12]
    return entry


# ------------------------------------------------------------------ the tracker (one per chain)
class Tracker:
    def __init__(self, cfg, chain, run, chain_home, watch_home, key, k=None, freeze=True):
        n = ncfg(cfg)
        self.cfg = cfg
        self.chain, self.run = chain, run
        self.home = chain_home
        self.state_path = os.path.join(chain_home, "noise_state.json")
        self.store_path = os.path.join(os.path.expanduser(watch_home), "_baseline.json")
        self.key = key
        self.k = int(k or n.get("k", 5))
        self.window = int(n.get("window", 3))
        self.slow_pct = float(n.get("slow_pct", 30))
        self.freeze = freeze
        self.gap_s = float(n.get("gap_s", 0) or 0) or 3 * float(cfg["watchdog"]["tick_s"])
        self.step = None
        self.out = None
        self.reader = None
        self.ident = {}
        self.samples = []         # {"t", "obs", "unknown", "other"}
        self.episodes = []        # sidecar episode records seen in this chain
        self.open = {}            # interval id -> record
        self.last_sample = None
        self.last_obs = None
        self.probe_gap = None
        self.seq = 0
        self.offsets = {}         # producer file -> bytes already read
        self.baseline = read_store(self.store_path).get(key)
        self._load()

    # ---- persistence across watchdog restarts
    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                s = json.load(f)
        except (OSError, ValueError):
            return
        if s.get("key") != self.key:
            return
        self.samples = s.get("samples", [])
        self.episodes = s.get("episodes", [])
        self.open = {k: dict(v, restarted=True) for k, v in (s.get("open") or {}).items()}
        self.last_sample = s.get("last_sample")
        self.seq = s.get("seq", 0)
        self.offsets = s.get("offsets", {})

    def _save(self):
        s = {"key": self.key, "samples": self.samples[-3000:], "episodes": self.episodes[-3000:], "open": self.open,
             "last_sample": self.last_sample, "seq": self.seq, "offsets": self.offsets}
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _emit(self, rec):
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        for d in {self.home, self.out} - {None}:
            try:
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, SIDE), "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass

    # ---- life cycle
    def resume(self, now):
        """Called when the watchdog (re)starts: the time it was not looking becomes a gap."""
        if self.last_sample is not None and now - self.last_sample > self.gap_s:
            self._emit({"v": V, "type": "gap", "chain": self.chain, "t_start": self.last_sample, "t_end": now,
                        "why": "watchdog down"})
            self.last_sample = now          # that stretch is recorded once, not again as "no samples"
        self._save()

    def start_step(self, step, phase, attempt, gpus):
        spec = step.get("episodes") or {}
        self.step = step
        self.out = os.path.expanduser(step["out"]) if step.get("out") else None
        f = spec.get("file")
        o = self.offsets.get(f) or [0, None]
        self.reader = EpisodeReader(spec, *(o if isinstance(o, list) else [o, None])) if f else None
        self.ident = {"run": self.run, "chain": self.chain, "step": step["name"], "phase": phase, "attempt": attempt,
                      "gpu": list(gpus)}

    def tick(self, now, gpus, gpu, apps, gpu_err, cpu_ok, our_pids, pmon_ok=None, all_cards=None):
        obs = observe(gpu, gpu_err, cpu_ok, pmon_ok)
        self.last_obs = obs
        per = classify(apps, gpus, our_pids, all_cards=all_cards) if obs["smi"] == "ok" else {}
        acc = account(gpu, per, set(gpus), self.cfg) if per else {}
        unknown = obs["smi"] != "ok" or any(a["state"] == "unseen" for a in acc.values())
        other = any(v["confirmed_other"] for v in per.values()) or any(a["state"] == "foreign" for a in acc.values())
        if self.last_sample is not None and now - self.last_sample > self.gap_s and self.probe_gap is None:
            self._emit({"v": V, "type": "gap", "chain": self.chain, "t_start": self.last_sample, "t_end": now,
                        "why": "no samples"})       # e.g. the machine slept: nobody looked, so nothing is clean
        self.samples.append({"t": now, "obs": obs, "unknown": unknown, "other": other})
        # probe failed: a gap while it lasts
        if obs["smi"] != "ok":
            self.probe_gap = self.probe_gap or (self.last_sample or now)
        elif self.probe_gap is not None:
            self._emit({"v": V, "type": "gap", "chain": self.chain, "t_start": self.probe_gap, "t_end": now,
                        "why": "probe failed"})
            self.probe_gap = None
        self.last_sample = now
        # foreign processes on our cards
        for g, v in per.items():
            iid = "other_gpu%s" % g
            if v["confirmed_other"]:
                if iid not in self.open:
                    reasons = [{"kind": "other_proc", "pid": a["pid"], "user": a.get("user"), "cmd": a.get("cmd"),
                                "mem_mb": a.get("mem_mb"), "sm_pct": None} for a in v["confirmed_other"]]
                    self._open(iid, [g], now, reasons, obs)
            elif iid in self.open:
                self._close(iid, now)
        # memory nobody listed (foreign) / processes we cannot tell apart (unseen)
        for g in per:
            a = acc.get(g) or {}
            for kind in ("foreign", "unseen"):
                iid = "%s_gpu%s" % (kind, g)
                if a.get("state") == kind and iid not in self.open:
                    self._open(iid, [g], now, [{"kind": kind, "used_mb": a.get("used_mb"), "ours_mb": a.get("ours_mb"),
                                                "residual_mb": a.get("residual_mb"), "util": a.get("util"),
                                                "why": a.get("why")}], obs)
                elif a.get("state") != kind and iid in self.open:
                    self._close(iid, now)
        self._episodes(now, obs)
        self._save()

    def _episodes(self, now, obs):
        if not self.reader:
            return
        new = self.reader.read()
        self.offsets[self.reader.spec["file"]] = [self.reader.offset, self.reader.sig]
        seen = {(e["step"], e["phase"], e["attempt"], e["episode_id"]) for e in self.episodes if e["episode_id"]}
        for r in new:
            ep = episode_record(r, self.reader.spec, self.ident)
            k = (ep["step"], ep["phase"], ep["attempt"], ep["episode_id"])
            if ep["episode_id"] and k in seen:
                continue
            seen.add(k)
            self.episodes.append(ep)
            self._emit(ep)
        if not new:
            return
        # judged per step and phase: steps of one chain may run different work, first episodes differ from the rest
        cur = (self.ident.get("step"), self.ident.get("phase"))
        exact = [e for e in self.episodes if e["timing"] == "exact" and (e["step"], e["phase"]) == cur]
        if not self.baseline and self.freeze and len(exact) >= self.k:
            self.freeze_baseline(exact[:self.k], "chain:%s" % self.chain)
        if not self.baseline or self.baseline.get("median_s") is None:
            return
        if self.baseline.get("step") not in (None, cur[0]):
            return          # the baseline was taken on another step: no comparison
        win = exact[-self.window:]
        if len(win) < self.window:
            return
        med = statistics.median(e["dur_s"] for e in win)
        lim = self.baseline["median_s"] * (1 + self.slow_pct / 100.0)
        gpus = self.ident.get("gpu") or []
        if med > lim and "slow" not in self.open:
            reason = {"kind": "slow", "window": [e["episode_id"] for e in win], "median_s": round(med, 3),
                      "baseline_s": self.baseline["median_s"]}
            self._open("slow", gpus, min(e["t_start"] for e in win), [reason], obs)
        elif med <= lim and "slow" in self.open:
            self._close("slow", now)

    def flush(self, now):
        """The step ended: read the episodes it wrote since the last tick (no new sample)."""
        if self.reader:
            self._episodes(now, self.last_obs or observe(None, "no sample", False))
            self._save()

    def freeze_baseline(self, eps, source):
        entry = make_baseline(eps, self.samples, self.cfg, source)
        if entry["n"] == 0:
            return None
        self.baseline = entry
        store = read_store(self.store_path)
        store[self.key] = entry
        try:
            write_store(self.store_path, store)
        except OSError:
            pass
        return entry

    def _open(self, kind, gpus, t0, reasons, obs):
        self.seq += 1
        b = self.baseline or {}
        rec = {"v": V, "type": "interval", "id": "%s_%s_%d" % (self.chain, kind, self.seq), "chain": self.chain,
               "gpu": list(gpus), "t_start": t0, "t_end": None, "reasons": reasons,
               "baseline": {"id": b.get("id"), "quality": b.get("quality", "pending"), "median_s": b.get("median_s")},
               "obs": {"pmon": obs["pmon"], "cpu": obs["cpu"]}}
        self.open[kind] = rec
        self._emit(rec)

    def _close(self, kind, now):
        rec = self.open.pop(kind)
        restarted = rec.pop("restarted", False)
        rec = dict(rec, t_end=now, closed_by="restart" if restarted else "clear")
        self._emit(rec)

    def close(self, now):
        for k in list(self.open):
            self._close(k, now)
        if self.probe_gap is not None:
            self._emit({"v": V, "type": "gap", "chain": self.chain, "t_start": self.probe_gap, "t_end": now,
                        "why": "probe failed"})
            self.probe_gap = None
        self._save()

    def status(self):
        b = self.baseline
        return {"open": [{"id": v["id"], "gpu": v["gpu"], "reasons": [r["kind"] for r in v["reasons"]]}
                         for v in self.open.values()],
                "baseline": ({"id": b.get("id"), "quality": b.get("quality"), "median_s": b.get("median_s"),
                              "n": b.get("n"), "source": b.get("source")} if b else {"quality": "pending"}),
                "obs": self.last_obs, "episodes": len(self.episodes),
                "timing_unknown": sum(1 for e in self.episodes if e["timing"] != "exact")}


# ------------------------------------------------------------------ reader side (tools, patrol)
def read_sidecar(path):
    """-> (episodes {episode_id: rec}, intervals {id: last rec}, gaps) or None if the file is missing."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    eps, ivs, gaps = {}, {}, []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if r.get("type") == "episode" and r.get("episode_id"):
            eps[r["episode_id"]] = r
        elif r.get("type") == "interval":
            ivs[r["id"]] = r
        elif r.get("type") == "gap":
            gaps.append(r)
    return eps, ivs, gaps


def marks(path, episode_ids):
    """For a readout: which of its episodes may be disturbed. -> {"sidecar": "ok"|"missing", "marked": {eid: [ids]},
    "unmatched": [eids not in the sidecar], "unknown_timing": [eids], "clean": [eids]}. A missing sidecar or an
    unmatched episode is reported as such, never as clean. "unobserved": {eid: [ids]} - episodes that overlap a time
    nobody looked (gap) or an "unseen" interval and nothing worse: not clean, not known to be disturbed."""
    got = read_sidecar(path)
    if got is None:
        return {"sidecar": "missing", "marked": {}, "unobserved": {}, "unmatched": list(episode_ids),
                "unknown_timing": [], "clean": []}
    eps, ivs, gaps = got
    out = {"sidecar": "ok", "marked": {}, "unobserved": {}, "unmatched": [], "unknown_timing": [], "clean": []}
    for eid in episode_ids:
        e = eps.get(eid)
        if e is None:
            out["unmatched"].append(eid)
            continue
        if e.get("timing") != "exact":
            out["unknown_timing"].append(eid)
            continue
        hit, blind = [], []
        for gp in gaps:
            if e["t_start"] < gp["t_end"] and e["t_end"] > gp["t_start"]:
                blind.append("gap:%s-%s" % (gp["t_start"], gp["t_end"]))
        for iv in ivs.values():
            on_card = not iv.get("gpu") or not e.get("gpu") or set(iv["gpu"]) & set(e["gpu"])
            te = iv["t_end"] if iv.get("t_end") is not None else float("inf")
            slow_win = any(eid in (r.get("window") or []) for r in iv.get("reasons", []))
            if slow_win or (on_card and e["t_start"] < te and e["t_end"] > iv["t_start"]):
                if all(r.get("kind") == "unseen" for r in iv.get("reasons") or [{}]) and iv.get("reasons"):
                    blind.append(iv["id"])
                else:
                    hit.append(iv["id"])
        if hit:
            out["marked"][eid] = sorted(hit)
        elif blind:
            out["unobserved"][eid] = sorted(blind)
        else:
            out["clean"].append(eid)
    return out
