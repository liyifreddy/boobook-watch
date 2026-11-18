"""First-episode readout gate (pure functions; used by boobook-up, the watchdog and the patrol).

The plan names the file the chain's first episode writes and the command that runs ONLY the first episode:
    "first_episode": {"file": "/data/out/s1/first_episode_check.json",
                      "cmd": "bash collect.sh s1 1 --resume", "step": "s1", "wait_min": 30}
The watchdog runs first_episode.cmd, checks the file, and starts the step's own cmd (the remaining episodes,
resuming) only when the check passes. A step that collects all episodes in one command cannot be stopped between
episode 1 and episode 2 from outside, so a plan without first_episode.cmd is refused.
or says why the chain has no episodes:
    "first_episode": {"exempt": "environment setup, no episodes"}

The file is the JSON object the experiment runner writes after its first episode. What it must say is
configured, not built in: watchdog.first_episode_require is a list of rules, each
    {"path": "a.b.c", "op": "true"}        the value at that dotted path is exactly true
    {"path": "a.b.c", "op": "not_null"}    the value is there and not null (any value, true or false, counts)
    {"path": "a.b.c", "op": "present"}     the key is there (null allowed)
The default is [{"path": "ok", "op": "true"}]: the runner says in one field whether its first episode is usable.
When a rule fails and the object holding the value has a "reason" string, the reason is quoted on the board.
A typical stricter set (recording read back, an evaluator that could judge, spec columns written):
    [{"path": "rec_readback.ok", "op": "true"}, {"path": "evaluator.available", "op": "true"},
     {"path": "evaluator.result", "op": "not_null"}, {"path": "spec.spec_ok", "op": "true"}]
An unknown op or a rule without a path refuses the start.
"""
import json
import os

OPS = ("true", "not_null", "present")
DEFAULT_REQUIRE = [{"path": "ok", "op": "true"}]
_MISSING = object()


def _v(x):
    return "missing" if x is _MISSING else json.dumps(x)


def rules(cfg):
    r = cfg["watchdog"].get("first_episode_require")
    return list(DEFAULT_REQUIRE) if r is None else list(r)


def bad_rules(cfg):
    """-> why or None: every rule needs a non-empty path and a known op."""
    for k, r in enumerate(rules(cfg)):
        if not isinstance(r, dict) or not isinstance(r.get("path"), str) or not r["path"].strip():
            return "watchdog.first_episode_require[%d]: needs a path" % k
        if r.get("op", "true") not in OPS:
            return "watchdog.first_episode_require[%d]: unknown op %r (known: %s)" % (k, r.get("op"), ", ".join(OPS))
    return None


def lookup(d, path):
    """-> (value or _MISSING, the object that holds it or None)."""
    cur, parent = d, None
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING, (cur if isinstance(cur, dict) else None)
        parent, cur = cur, cur[part]
    return cur, parent


def rule(plan, cfg):
    """-> (spec, refusal). spec: None (no gate) | {"exempt": reason} | {"file", "step", "wait_min"}; refusal: text or None."""
    w = cfg["watchdog"]
    fe = plan.get("first_episode")
    if fe is not None or w.get("require_first_episode"):
        why = bad_rules(cfg)
        if why:
            return None, why
    if fe is None:
        if w.get("require_first_episode"):
            return None, "the plan has no first_episode (the file the first episode writes, or an exempt reason)"
        return None, None
    if not isinstance(fe, dict):
        return None, "first_episode must be an object with file, or exempt"
    if fe.get("exempt") is not None:
        if not isinstance(fe["exempt"], str) or not fe["exempt"].strip():
            return None, "first_episode.exempt needs a reason"
        return {"exempt": fe["exempt"].strip()}, None
    f = fe.get("file")
    if not isinstance(f, str) or not os.path.isabs(os.path.expanduser(f)):
        return None, "first_episode.file must be an absolute path"
    if not isinstance(fe.get("cmd"), str) or not fe["cmd"].strip():
        return None, ("first_episode.cmd is needed: the command that runs only the first episode (the step's cmd "
                      "runs the rest after the readout is checked; one command for all episodes cannot be stopped "
                      "between episode 1 and 2)")
    names = [s["name"] for s in plan.get("steps", [])]
    step = fe.get("step") or (names[0] if names else None)
    if step not in names:
        return None, "first_episode.step %r is not a step of this plan" % step
    wait = fe.get("wait_min", w.get("first_episode_wait_min", 30))
    return {"file": os.path.expanduser(f), "cmd": fe["cmd"], "step": step, "wait_min": float(wait)}, None


def check(path, cfg):
    """-> (state, why). state: "ok" | "missing" | "unreadable" | "bad"."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return "missing", "no file %s" % path
    except OSError as e:
        return "unreadable", "%s: %s" % (path, e)
    try:
        d = json.loads(text)
    except ValueError as e:
        return "unreadable", "%s is not JSON (%s)" % (path, e)
    if not isinstance(d, dict):
        return "bad", "%s is not a JSON object" % path
    why = []
    for r in rules(cfg):
        op = r.get("op", "true")
        val, holder = lookup(d, r["path"])
        if op == "true":
            ok = val is True
        elif op == "not_null":
            ok = val is not _MISSING and val is not None
        else:
            ok = val is not _MISSING
        if not ok:
            reason = holder.get("reason") if isinstance(holder, dict) and isinstance(holder.get("reason"), str) else None
            why.append("%s is %s (want %s)%s" % (r["path"], _v(val), op, (": " + reason) if reason else ""))
    return ("bad", "; ".join(why)) if why else ("ok", None)
