"""One place for every value that depends on the platform, the team or the language.

A config is a JSON file (see examples/boobook.example.json and docs/config.md).
Nothing here knows about any particular machine: host names, addresses, keys and
ports come from the user's own ssh configuration, never from this tool.

Lookup order: explicit path -> $BOOBOOK_CONFIG -> ./boobook.json -> ~/.config/boobook/config.json
(`boobook init` links it to the deploy directory it writes) -> built-in defaults.
Relative paths inside the file are resolved against the file's directory.

Time: the user picks ONE IANA zone (`display_tz`); every machine shows and reads times in it.
`boobook-init` writes a first config with the zone of the computer it runs on. Stored times are
epoch seconds or ISO 8601 with an offset; times written without an offset are read in display_tz.
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime, timedelta

DEFAULTS = {
    "lang": "en",                 # "en" | "zh"; message templates in i18n.py
    "messages": {},               # optional overrides: {"key": "template"}
    "display_tz": None,           # IANA name chosen by the user (boobook-init fills it); None = zone of the computer reading the config
    "host": None,                 # how this machine names itself in alerts; None = hostname
    "default_owner": None,        # owner used when a plan names none (boobook init fills $USER)
    "watch_home": "~/boobook/watch",   # chain directories live in <watch_home>/<chain>/
    "own_users": [],              # extra user names whose processes count as "ours"
    "gpu": {"backend": "auto",    # "auto" (nvidia-smi if present) | "nvidia" | "none" | "fake"
            "fake_file": None},   # backend "fake": JSON file {"gpus": [...], "apps": [...]}, for tests
    "disks": {"/": 1500},         # disk guard: mount point -> minimum free MB
    "watchdog": {
        "tick_s": 30, "dedup_s": 1800, "hourly_cap": 20, "kill_grace_s": 30,
        "idle_min": 20, "idle_util": 5,
        "crash_retries": 3, "crash_rcs": [139, 134, -11, -6, 137],
        "stale_min": 30, "empty_mem_mb": 2000,   # MB, or "auto" = this GPU's memory at chain start + empty_auto_margin_mb
        "empty_auto_margin_mb": 1024, "empty_wait_min": 20,
        "continue_on_fail": True,
        "snapshot_steps": True,   # write a machine snapshot at each step start / end
        "cpu_sample_s": 1.0,      # CPU sampling window for snapshots
        "on_chain_end": None,     # optional shell command after ALL_DONE / CHAIN_FAIL (e.g. a shutdown call)
        "hook_timeout_s": 300,
        "legacy_state_words": False,  # write v1 display words into status.json "state" (code in "state_code")
        "home_min_free_mb": 200, "largest_dirs_budget_s": 10,   # when a disk is low: time spent finding its biggest directories  # the chain directory's disk must keep this much free before a new step starts
        # GPU readout missing / a needed GPU not in the readout: never treated as "empty".
        # "wait" = wait with a ⛔ until the readout is back; "start_after" = start anyway after gpu_unknown_wait_min with a ⛔
        "gpu_unknown_policy": "wait", "gpu_unknown_wait_min": 20,
        # first-episode readout gate (see first_episode.py): true = a plan must name first_episode.file or an exempt reason
        "require_first_episode": False, "first_episode_wait_min": 30,
        "first_episode_require": [{"path": "ok", "op": "true"}],   # what the readout must say (first_episode.py)
    },
    # card intake check (intake.py, docs/config.md): off until every entry point on the card is the new one
    "intake": {
        "require_intake": False,            # true = an ordinary chain needs a passed intake credential on the card
        "enabled": False,                   # card check: hardware part (hw) + protocol numbers vs baseline, bad_gpus
        "hw_required": None,                # with enabled: no credential unless the hw part ran (None = same as enabled)
        "proto_tol": 0,                     # protocol numbers: max abs difference per start from the baseline
        "collect_cmd": None,                # template: {out} fresh run dir, {seeds}, {rounds}, {run_id}
        "readout_cmd": None,                # template: {out}; must write {out}/readout.json (structured readout)
        "seeds": [], "rounds": 3, "pass_min": None,   # pass_min: must be set when intake is used
        "tools_version": None, "gpus": [0],
        "episodes": None,                   # the collect step's per-episode JSONL spec (noise.py), for the baseline
        "env_sh": None, "python": "python3", "instance_id_cmd": None,
        "fingerprint_paths": [],            # [{"root", "mode": content|stat, "include", "exclude"}] or {"file"}
        "fingerprint_exclude": [], "scan_timeout_s": 300, "host_lock_timeout_s": 600,
    },
    # compute noise floor (noise.py): records and marks yellow, never blocks a chain
    "noise": {"enabled": False, "slow_pct": 30, "window": 3, "k": 5, "require_pmon": False, "gap_s": 0,
              "card_floor_mb": 500, "foreign_mem_mb": 1024},
    # board extras (patrol): a per-card table of free cards; off = the board is unchanged
    "board": {"gpu_table": False, "busy_util": 10},
    "patrol": {
        "local_hosts": ["local"],           # host names that mean THIS computer: no ssh, probe and start run here
        "hosts_file": "hosts.tsv",          # alias <TAB> patrol(yes/no) <TAB> note ; '#' lines skipped
        "hosts_cmd": None,                  # or: a shell command that prints one host alias per line
        "expect_file": "expect.tsv",
        "expect_columns": ["host", "chain", "home", "plan_end", "owner", "note"],
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=25"],
        "remote_python": "python3",
        "timeout_s": 90,
        "hb_stale_s": 300, "log_stale_s": 1800, "eta_late_s": 1800,
        "idle_util": 5, "idle_mem_mb": 1000,
        "other_gpu_mem_mb": 1000,           # GPU memory held by processes that are not ours
        "other_cpu_pct": 100,               # CPU % used by processes that are not ours
        "load_per_cpu": 1.0,                # 1-min load / CPU count above this = busy machine
        "cpu_sample_s": 1.0,
        "max_lines": 60,
        "out_dir": "patrol_out",
        "one_chain_per_host": True,         # more than one running chain on a machine -> ⚠️ contention, owners named
        "mark_ended": False,                # true = the patrol writes [done] / [failed] / [stopped] into expect rows of ended chains
        "ended_grace_min": 60,              # a chain ended this long ago with unacknowledged alerts -> one ⚠️ "ack / deregister", not ⛔
        "heartbeat_push": None,             # e.g. ["scp", "-q", "{file}", "relay:boobook/local_patrol.json"]: tell the relay we ran
        # optional checks, all off by default (docs/config.md "Patrol: optional checks")
        "stale_needs_cpu": False,           # a quiet log counts as stuck only if the step's CPU time did not move either
        "stale_cpu_sample_s": 20,           #   CPU sampling window on the machine for that check
        "rate": False,                      # per chain: output files counted in the last two windows (plan "rate")
        "cvd_check": False,                 # GPU processes whose CUDA_VISIBLE_DEVICES does not include the card they are on
        "flock": False,                     # a round that finds the previous one still running skips instead of overlapping
    },
    # marker-driven release (release.py, docs/release.md): off by default; only ever "stop", never "destroy"
    "release": {"enabled": False, "markers": [], "cmd": None, "verify_cmd": None, "interval_s": 600,
                "log": "~/boobook/release.log"},
    # outside long job, resumed once (external.py, docs/external.md): off by default
    "external": {"enabled": False, "tick_s": 60, "retries": 1, "state_dir": "~/boobook/external"},
    "relay": {
        "ssh_config": None,                 # path to an ssh_config the user maintains; the tool never writes one
        "python": "python3",
        "probe_path": "~/boobook/probe.py",
        "allowed_root": None,               # probe directories must live under this prefix; None = the parent of watch_home
        "local_heartbeat_file": None,       # where heartbeat_push puts local_patrol.json on the relay
        "local_stale_min": 60,              # local patrol silent longer than this -> ⚠️ on the relay board
    },
    "up": {"code_dir": "~/boobook/code",   # on the machine; "~/" = the remote user's home
           "send_notify": False,           # copy notify.sinks into the machine's config (off: secrets stay on your computer)
           "ssh_timeout_s": 180,           # each ssh / scp of boobook up gives up after this (a hung session says why)
           # extra files a chain needs on the machine, sent with the package by boobook up (deploy.py), e.g. the
           # intake protocol: [{"from": "proto", "to": "~/boobook/proto"}]; "from" is relative to this config's directory
           "files": []},
    "notify": {"sinks": []},                # default: nothing is pushed; events.log is always written
    # optional agent steward after each patrol round (steward.py, docs/steward.md): off = the patrol is unchanged
    "steward": {
        "enabled": False,
        "cmd": None,                        # shell template: {prompt_file} {round_dir} {board} {last_json}; stdout = the agent's text
        "guide": None,                      # the steward guide (examples/steward_guide.en.md is a start)
        "timeout_s": 600, "max_lines": 40,
        "actions": {},                      # whitelist: name -> "command template {key}" or {"cmd": ..., "help": ...}
        "action_max_per_hour": 1, "action_timeout_s": 300,
        "action_max_per_round": 2,          # at most this many actions run in one round, whatever their targets
        "out_dir": None,                    # default <patrol.out_dir>/steward
        "detach": True,                     # the patrol does not wait for the agent
    },
}

PATH_KEYS = [("patrol", "hosts_file"), ("patrol", "expect_file"), ("patrol", "out_dir"), ("relay", "ssh_config"), ("steward", "guide"), ("steward", "out_dir")]


def _merge(base, over):
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


class ConfigError(SystemExit):
    """A config value that cannot be used. Subclass of SystemExit so entry points stop with the message."""


def user_config_path():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "boobook", "config.json")


def find_config(path=None):
    """explicit -> $BOOBOOK_CONFIG -> ./boobook.json -> ~/.config/boobook/config.json -> None (defaults)."""
    if path or os.environ.get("BOOBOOK_CONFIG"):
        return path or os.environ.get("BOOBOOK_CONFIG")
    for c in (os.path.join(os.getcwd(), "boobook.json"), user_config_path()):
        if os.path.isfile(c):
            return c
    return None


def load(path=None, overrides=None):
    cfg = copy.deepcopy(DEFAULTS)
    path = find_config(path)
    base_dir = os.getcwd()
    if path:
        path = os.path.realpath(os.path.expanduser(path))   # a linked ~/.config file resolves against the deploy dir
        with open(path, encoding="utf-8") as f:
            _merge(cfg, json.load(f))
        base_dir = os.path.dirname(path)
    _merge(cfg, overrides or {})
    for sec, key in PATH_KEYS:
        v = cfg[sec].get(key)
        if v and not os.path.isabs(os.path.expanduser(v)):
            cfg[sec][key] = os.path.join(base_dir, v)
        elif v:
            cfg[sec][key] = os.path.expanduser(v)
    if not cfg["relay"].get("allowed_root"):
        cfg["relay"]["allowed_root"] = os.path.dirname(os.path.expanduser(cfg["watch_home"]).rstrip("/")).rstrip("/") + "/"
    cfg["_path"] = path
    validate(cfg)
    return cfg


def validate(cfg):
    """Checks that must fail at start, not in the middle of a night."""
    _zone(cfg)
    em = cfg["watchdog"].get("empty_mem_mb")
    if em != "auto" and not (isinstance(em, (int, float)) and not isinstance(em, bool)):
        raise ConfigError("watchdog.empty_mem_mb must be a number of MB or \"auto\", got %r" % (em,))
    pol = cfg["watchdog"].get("gpu_unknown_policy")
    if pol not in ("wait", "start_after"):
        raise ConfigError("watchdog.gpu_unknown_policy must be 'wait' or 'start_after', got %r" % (pol,))


# keys a GPU machine needs; everything else (patrol commands, relay, notify secrets) stays on the user's computer
REMOTE_KEYS = ("lang", "messages", "display_tz", "default_owner", "watch_home", "own_users", "gpu", "disks", "watchdog", "intake", "noise")
REMOTE_PATROL_KEYS = ("other_gpu_mem_mb", "other_cpu_pct", "load_per_cpu")   # used by on-machine snapshots


def remote_config(cfg, plan=None):
    """The config a GPU machine gets from boobook-up: only what the watchdog reads, with the time zone made explicit."""
    out = {k: copy.deepcopy(cfg[k]) for k in REMOTE_KEYS if k in cfg}
    out["display_tz"] = zone_name(cfg)
    out["patrol"] = {k: cfg["patrol"][k] for k in REMOTE_PATROL_KEYS if k in cfg["patrol"]}
    if cfg.get("up", {}).get("send_notify"):
        out["notify"] = copy.deepcopy(cfg.get("notify") or {"sinks": []})
    if (out.get("gpu") or {}).get("backend") == "fake":
        out["gpu"] = {"backend": "fake", "fake_file": out["gpu"].get("fake_file")}
    return out


# ------------------------------------------------------------------ time
def _load_zone(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as e:
        raise ConfigError("display_tz %r is not a usable IANA time zone (%r). Use a name like 'Europe/Madrid' "
                          "(boobook-init fills it from your computer); if the name is right, install the tzdata package." % (name, e))


def _zone(cfg):
    name = (cfg or {}).get("display_tz")
    if not name:
        return None
    return _load_zone(name)


def detect_local_tz(environ=None, localtime="/etc/localtime", timezone_file="/etc/timezone"):
    """IANA name of THIS computer's zone, or None. Only real IANA names count (not 'CET' or '+01')."""
    environ = os.environ if environ is None else environ
    cands = []
    tz = (environ.get("TZ") or "").lstrip(":")
    if tz:
        cands.append(tz.split("zoneinfo/", 1)[-1])
    try:
        link = os.path.realpath(localtime)
        if "zoneinfo/" in link:
            cands.append(link.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    try:
        with open(timezone_file, encoding="utf-8") as f:
            cands.append(f.read().strip())
    except OSError:
        pass
    for c in cands:
        if "/" in c or c == "UTC":
            try:
                _load_zone(c)
                return c
            except ConfigError:
                continue
    return None


def zone_name(cfg):
    """The IANA name in use: configured, else this computer's own (None if it cannot be determined)."""
    return (cfg or {}).get("display_tz") or detect_local_tz()


def machine_zone_note(cfg, ts=None):
    """-> None if this machine's clock zone shows the same offset as display_tz now, else (machine_label, display_label)."""
    import time
    z = _zone(cfg)
    if z is None:
        return None
    ts = ts or time.time()
    here = datetime.fromtimestamp(ts).astimezone()
    there = datetime.fromtimestamp(ts, z)
    if here.utcoffset() == there.utcoffset():
        return None
    lab = lambda d: "%s (UTC%s)" % (d.tzname(), d.strftime("%z")[:3] + ":" + d.strftime("%z")[3:])  # noqa: E731
    return lab(here), "%s %s" % (cfg["display_tz"], lab(there))


def to_dt(ts, cfg=None):
    """epoch -> aware datetime in the display zone (the local zone when display_tz is empty; DST-correct per instant)."""
    z = _zone(cfg)
    return datetime.fromtimestamp(ts, z) if z else datetime.fromtimestamp(ts).astimezone()


def now_dt(cfg=None):
    import time
    return to_dt(time.time(), cfg)


def iso(ts, cfg=None):
    """Stored times always carry their offset."""
    return to_dt(ts, cfg).isoformat(timespec="seconds") if ts else None


def hm(ts, cfg=None, fmt="%m-%d %H:%M %Z"):
    """Human time: date, hour:minute and zone by default."""
    return to_dt(ts, cfg).strftime(fmt) if ts else "?"


def parse_time(s, cfg=None, now=None):
    """'2026-01-02T08:30[+01:00]' | '01-02 08:30' | '08:30' (today, or tomorrow if that is > 6 h ago) -> epoch.
    Times without an offset are read in the display zone. Anything unreadable (also '25:99') -> None, never an exception."""
    try:
        return parse_time_strict(s, cfg, now)
    except ValueError:
        return None


def parse_time_strict(s, cfg=None, now=None):
    """Same as parse_time but raises ValueError with the reason (for checking a plan before it is registered)."""
    if not s:
        return None
    s = str(s).strip()
    z = _zone(cfg)
    try:
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=z) if z else d.astimezone()
        return d.timestamp()
    except ValueError:
        pass
    m = re.fullmatch(r"(?:(\d{1,2})-(\d{1,2})\s+)?(\d{1,2}):(\d{2})", s)
    if not m:
        raise ValueError("time %r: use 'HH:MM', 'MM-DD HH:MM' or ISO 8601" % s)
    n = to_dt(now, cfg) if now else now_dt(cfg)
    mo, dd, H, M = m.groups()
    try:
        d = n.replace(hour=int(H), minute=int(M), second=0, microsecond=0)
        if mo:
            d = d.replace(month=int(mo), day=int(dd))
    except ValueError as e:
        raise ValueError("time %r: %s" % (s, e))
    if not mo and d < n - timedelta(hours=6):
        d += timedelta(days=1)
    if not z:  # re-anchor in local time so a DST change between now and then is respected
        d = d.replace(tzinfo=None).astimezone()
    else:      # re-anchor in the display zone for the same reason
        d = d.replace(tzinfo=None).replace(tzinfo=z)
    return d.timestamp()


def absolute_time(s, cfg=None, now=None):
    """Resolve a user's time once (at registration) to ISO with offset, so it never rolls over to 'tomorrow' later."""
    e = parse_time_strict(s, cfg, now)
    return iso(e, cfg) if e else ""


# ------------------------------------------------------------------ first config
def init_config(path, tz=None, example=None):
    """Write a first config from the example, with display_tz = tz or this computer's IANA zone. Never overwrites."""
    if os.path.exists(path):
        raise ConfigError("%s exists; not overwritten (edit display_tz there if needed)" % path)
    tz = tz or detect_local_tz()
    if not tz:
        raise ConfigError("cannot tell this computer's IANA time zone; run again with --tz Area/City (e.g. Europe/Madrid)")
    _load_zone(tz)
    example = example or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples",
                                      "boobook.example.json")
    with open(example, encoding="utf-8") as f:
        raw = json.load(f)
    raw["display_tz"] = tz
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "x", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return tz


def main(argv=None):
    """`boobook-init` is now the wizard in init.py (kept as an alias)."""
    from . import init
    return init.main(argv)


if __name__ == "__main__":
    import sys
    sys.exit(main())
