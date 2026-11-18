"""Optional agent steward (config `steward`, off by default; docs/steward.md).

After a patrol round, boobook can start ONE agent command of your choice (any CLI agent: opencode, claude, ...)
and feed it this round's board plus a written guide. The agent writes a short judgement. If it wants a repair,
it may ask for one with a line

    ACTION: <name> key=value key=value

and boobook runs it only if <name> is in `steward.actions` (a whitelist of command templates you wrote),
every value is a plain token (not starting with '-', no '..', absolute paths only under watch_home or the
deploy directory), at most `action_max_per_round` actions run per round, and that same action has not run more than `action_max_per_hour` times in the
last hour. Everything else is refused and logged. The agent itself never gets a shell from boobook: whether
its own tools are read-only is up to the command you configure (see the examples in docs/steward.md).

One round at a time: a lock file; if the previous round is still running, this one is skipped with one line.
Every round is archived under <out_dir>/rounds/<time>/ (prompt.txt, agent_out.txt, actions.jsonl), and the
journal <out_dir>/steward.md gets the agent's text and what was run or refused.

    boobook-steward --once          # one round now, on the last board (cron or by hand)
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import string
import subprocess
import sys
import time

from . import config as C
from .i18n import t

ACTION_RE = re.compile(r"^\s*ACTION:\s*([A-Za-z0-9_.-]+)\s*(.*?)\s*$")
VALUE_RE = re.compile(r"^[A-Za-z0-9_.:/@+-]{1,200}$")
SKIPPED = 75
# what the steward is given: the patrol writes these next to board.md / last.json when steward.enabled,
# with other processes' command lines removed (only machine, card, user and numbers stay)
STEWARD_BOARD = "board_steward.md"
STEWARD_LAST = "last_steward.json"
CMD_KEYS = ("cmd", "cmdline", "args", "argv", "env")


def redact(x):
    """Deep copy of probe / patrol data with every command-line field replaced by '-'."""
    if isinstance(x, dict):
        return {k: ("-" if k in CMD_KEYS and isinstance(v, (str, list)) else redact(v)) for k, v in x.items()}
    if isinstance(x, list):
        return [redact(v) for v in x]
    return x


def out_dir(cfg, patrol_out=None):
    d = cfg["steward"].get("out_dir")
    return os.path.expanduser(d) if d else os.path.join(patrol_out or cfg["patrol"]["out_dir"], "steward")


def _journal(sd, text):
    with open(os.path.join(sd, "steward.md"), "a", encoding="utf-8") as f:
        f.write(text.rstrip("\n") + "\n")


def parse_actions(text):
    """[(name, {key: value}, raw_line, error_or_None)] for every ACTION: line."""
    out = []
    for line in (text or "").splitlines():
        m = ACTION_RE.match(line)
        if not m:
            continue
        args, err = {}, None
        for tok in m.group(2).split():
            k, eq, v = tok.partition("=")
            if not eq or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k) or not VALUE_RE.match(v):
                err = "bad_arg"
                break
            args[k] = v
        out.append((m.group(1), args, line.strip(), err))
    return out


def _recent(sd, name, args, now):
    n = 0
    try:
        with open(os.path.join(sd, "actions.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("ran") and r.get("name") == name and r.get("args") == args and now - r.get("epoch", 0) < 3600:
                    n += 1
    except FileNotFoundError:
        pass
    return n


def allowed_roots(cfg):
    """Absolute paths an action value may point into: watch_home and the deploy directory (the config's folder)."""
    roots = [os.path.realpath(os.path.expanduser(cfg.get("watch_home") or "~/boobook/watch"))]
    if cfg.get("_path"):
        roots.append(os.path.dirname(os.path.realpath(cfg["_path"])))
    return roots


def value_problem(cfg, v):
    """-> None if an action value is safe to put into a template, else a refusal code.
    No option injection (leading '-'), no '..', absolute paths only inside allowed_roots(cfg)."""
    if v.startswith("-"):
        return "bad_option"
    if ".." in v:
        return "bad_path"
    if v.startswith("/"):
        rp = os.path.realpath(v)
        if not any(rp == r or rp.startswith(r.rstrip("/") + "/") for r in allowed_roots(cfg)):
            return "bad_path"
    return None


def run_action(cfg, sd, name, args, err, now, runner=subprocess.run, ran_this_round=0):
    st = cfg["steward"]
    rec = {"epoch": int(now), "name": name, "args": args, "ran": False}
    spec = (st.get("actions") or {}).get(name)
    vp = None if err else next((p for p in (value_problem(cfg, v) for v in args.values()) if p), None)
    if err:
        rec["refused"] = err
    elif not spec:
        rec["refused"] = "not_whitelisted"
    elif vp:
        rec["refused"] = vp
    elif ran_this_round >= int(st.get("action_max_per_round", 2)):
        rec["refused"] = "round_limit"
    else:
        tpl = spec["cmd"] if isinstance(spec, dict) else spec
        fields = {f for _, f, _, _ in string.Formatter().parse(tpl) if f}
        if set(args) != fields:
            rec["refused"] = "args_mismatch"
        elif _recent(sd, name, args, now) >= int(st.get("action_max_per_hour", 1)):
            rec["refused"] = "rate_limit"
        else:
            cmd = tpl.format(**{k: shlex.quote(v) for k, v in args.items()})
            rec["cmd"] = cmd
            try:
                r = runner(cmd, shell=True, capture_output=True, text=True, timeout=int(st.get("action_timeout_s", 300)))
                rec.update(ran=True, rc=r.returncode, out=((r.stdout or "") + (r.stderr or ""))[-400:])
            except subprocess.TimeoutExpired:
                rec.update(ran=True, rc=None, out="timeout")
    with open(os.path.join(sd, "actions.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def build_prompt(cfg, patrol_out, n, now):
    st = cfg["steward"]
    guide = ""
    if st.get("guide"):
        with open(st["guide"], encoding="utf-8") as f:
            guide = f.read()
    acts = st.get("actions") or {}
    alist = "\n".join("- %s: %s" % (k, (v.get("help") if isinstance(v, dict) else "") or (v["cmd"] if isinstance(v, dict) else v))
                      for k, v in acts.items()) or t(cfg, "nothing")
    try:
        with open(os.path.join(patrol_out, STEWARD_BOARD), encoding="utf-8") as f:
            board = f.read()
    except FileNotFoundError:
        board = t(cfg, "st_no_board")
    return "\n\n".join([guide.strip(), t(cfg, "st_prompt_head", n=n, ts=C.iso(now, cfg), actions=alist,
                                         last=os.path.join(patrol_out, STEWARD_LAST)), board]).strip() + "\n"


def run_once(cfg, patrol_out=None, runner=subprocess.run):
    """One steward round. Returns 0 ok, 1 agent failed / wrote nothing, SKIPPED (75) if the last round still runs."""
    st = cfg["steward"]
    patrol_out = patrol_out or cfg["patrol"]["out_dir"]
    sd = out_dir(cfg, patrol_out)
    os.makedirs(os.path.join(sd, "rounds"), exist_ok=True)
    lock = open(os.path.join(sd, "round.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        _journal(sd, t(cfg, "st_skipped", ts=C.iso(time.time(), cfg)))
        lock.close()
        return SKIPPED
    try:
        now = time.time()
        n = len(os.listdir(os.path.join(sd, "rounds"))) + 1
        rd = os.path.join(sd, "rounds", time.strftime("%Y%m%d_%H%M%S", time.localtime(now)) + "_%d" % n)
        os.makedirs(rd)
        with open(os.path.join(sd, "HEARTBEAT"), "w") as f:
            f.write("%d\n" % now)
        prompt = build_prompt(cfg, patrol_out, n, now)
        pf = os.path.join(rd, "prompt.txt")
        with open(pf, "w", encoding="utf-8") as f:
            f.write(prompt)
        _journal(sd, "\n" + t(cfg, "st_round", n=n, ts=C.iso(now, cfg)))
        if not st.get("cmd"):
            _journal(sd, t(cfg, "st_no_cmd"))
            return 1
        cmd = st["cmd"].format(prompt_file=shlex.quote(pf), round_dir=shlex.quote(rd),
                               board=shlex.quote(os.path.join(patrol_out, STEWARD_BOARD)),
                               last_json=shlex.quote(os.path.join(patrol_out, STEWARD_LAST)))
        rc, text = None, ""
        try:
            r = runner(cmd, shell=True, cwd=rd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=int(st.get("timeout_s", 600)))
            rc, text = r.returncode, r.stdout or ""
            err = r.stderr or ""
        except subprocess.TimeoutExpired as e:
            text = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = "timeout"
        with open(os.path.join(rd, "agent_out.txt"), "w", encoding="utf-8") as f:
            f.write(text + ("\n--- stderr ---\n" + err if err else ""))
        lines = text.strip().splitlines()[: int(st.get("max_lines", 40))]
        if not lines:
            _journal(sd, t(cfg, "st_agent_silent", rc=rc, dir=rd))
        else:
            _journal(sd, "\n".join(lines))
        done = refused = 0
        for name, args, raw, perr in parse_actions(text):
            rec = run_action(cfg, sd, name, args, perr, time.time(), runner, ran_this_round=done)
            with open(os.path.join(rd, "actions.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if rec["ran"]:
                done += 1
                _journal(sd, t(cfg, "st_action_ran", line=raw, rc=rec["rc"]))
            else:
                refused += 1
                _journal(sd, t(cfg, "st_action_refused", line=raw, why=t(cfg, "st_why_" + rec["refused"])))
        _journal(sd, t(cfg, "st_round_end", done=done, refused=refused, rc=rc))
        with open(os.path.join(sd, "ROUND_END"), "w") as f:
            f.write("%d\n" % time.time())
        return 0 if lines and rc == 0 else 1
    finally:
        lock.close()


def kick(cfg, patrol_out):
    """Called by the patrol after a round when steward.enabled. Detached by default so the patrol never waits."""
    st = cfg["steward"]
    if not st.get("detach", True):
        return run_once(cfg, patrol_out)
    args = [sys.executable, "-m", "boobook_watch.steward", "--once", "--patrol-out", patrol_out]
    if cfg.get("_path"):
        args += ["--config", cfg["_path"]]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    subprocess.Popen(args, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook-steward", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--once", action="store_true", help="run one round now (also without steward.enabled)")
    ap.add_argument("--patrol-out", help="patrol output directory (default: patrol.out_dir)")
    a = ap.parse_args(argv)
    cfg = C.load(a.config)
    if not a.once:
        ap.print_help()
        return 2
    return run_once(cfg, a.patrol_out)


if __name__ == "__main__":
    sys.exit(main())
