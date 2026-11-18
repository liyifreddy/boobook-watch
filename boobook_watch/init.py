"""`boobook init [DIR]`: detect this computer, ask at most four questions, write a deploy directory that works.

DIR (default ~/boobook-deploy) gets:
  boobook.json        config: language, time zone, owner, watch_home, disks, GPU backend, "auto" empty-GPU threshold
  hosts.tsv           the machines to watch ("local" = this computer, no ssh)
  expect.tsv          what should be running (boobook up adds rows)
  plans/hello.json    a two-step demo chain; plans/hello_step.py is what its steps run
  README.txt          the next commands
Existing files are never overwritten. ~/.config/boobook/config.json is linked to the new config when it does
not exist yet, so `boobook patrol` finds it from any directory. --yes takes every default (scripts, CI).
At the end the optional features are listed (all off) and one question asks which to turn on now.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from . import doctor as D          # noqa: E402
from .i18n import t                # noqa: E402

# Optional features, all off by default. Each one: key, the config switch (section, key) and the value that
# turns it on, its doc page. A feature whose switch is None needs more than a switch: init only points to its doc.
# Features added later register here (one entry each); init lists whatever is in this table.
OPTIONAL_FEATURES = [
    {"key": "first_episode", "switch": ("watchdog", "require_first_episode"), "on": True, "doc": "docs/plan-schema.md"},
    {"key": "noise", "switch": ("noise", "enabled"), "on": True, "doc": "docs/noise.md"},
    {"key": "gpu_table", "switch": ("board", "gpu_table"), "on": True, "doc": "docs/noise.md"},
    {"key": "card_check", "switch": ("intake", "enabled"), "on": True, "doc": "docs/plan-schema.md"},
    {"key": "stuck_cpu", "switch": ("patrol", "stale_needs_cpu"), "on": True, "doc": "docs/config.md"},
    {"key": "output_rate", "switch": ("patrol", "rate"), "on": True, "doc": "docs/config.md"},
    {"key": "cvd_check", "switch": ("patrol", "cvd_check"), "on": True, "doc": "docs/config.md"},
    {"key": "patrol_flock", "switch": ("patrol", "flock"), "on": True, "doc": "docs/config.md"},
    {"key": "deadlines", "switch": None, "doc": "docs/plan-schema.md"},
    {"key": "release", "switch": None, "doc": "docs/release.md"},
    {"key": "external", "switch": None, "doc": "docs/external.md"},
    {"key": "intake", "switch": None, "doc": "docs/config.md"},
    {"key": "steward", "switch": None, "doc": "docs/steward.md"},
    {"key": "notify", "switch": None, "doc": "docs/notify/"},
    {"key": "chain_end_hook", "switch": None, "doc": "docs/config.md"},
    {"key": "relay", "switch": None, "doc": "docs/relay.md"},
]

HELLO_STEP = r'''#!/usr/bin/env python3
"""Demo step for plans/hello.json. `gpu SECONDS`: keep GPU 0 a little busy (needs torch; without it, just wait).
`report`: print one line. Standard library only; torch is used when it is there."""
import sys
import time

what = sys.argv[1] if len(sys.argv) > 1 else "report"
if what == "gpu":
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 60
    t_end = time.time() + secs
    try:
        import torch
        if not torch.cuda.is_available():
            raise ImportError("no CUDA")
        x = torch.randn(2048, 2048, device="cuda")
        while time.time() < t_end:
            y = x @ x
            torch.cuda.synchronize()
            time.sleep(0.05)
        print("hello: used the GPU for %.0f s" % secs)
    except ImportError as e:
        print("hello: no torch / CUDA (%s), waiting %.0f s instead" % (e, secs))
        time.sleep(max(0.0, t_end - time.time()))
else:
    print("hello: step 2 ran at %s" % time.strftime("%H:%M:%S"))
'''


def ask(question, default, interactive, inp=input, out=sys.stdout):
    if not interactive:
        return default
    try:
        v = inp("%s [%s]: " % (question, default)).strip()
    except EOFError:
        return default
    return v or default


def hello_plan(deploy, owner, gpus, step_py):
    out = os.path.join(deploy, "out", "hello")
    py = "python3 %s" % step_py
    s1 = {"name": "s1_gpu", "cmd": "mkdir -p %s && %s gpu 60 && touch \"$BOOBOOK_DONE\"" % (out, py),
          "done": os.path.join(out, "s1.done"), "eta_min": 1}
    s2 = {"name": "s2_report", "cmd": "%s report && touch \"$BOOBOOK_DONE\"" % py,
          "done": os.path.join(out, "s2.done"), "needs_ok": True, "eta_min": 1}
    plan = {"chain": "hello", "owner": owner, "gpus": gpus, "steps": [s1, s2]}
    if not gpus:
        for s in plan["steps"]:
            s["gpu_check"] = False
    return plan


def build_config(det, lang, tz, owner, watch_home, disks, gpu_found):
    cfg = {"lang": lang, "display_tz": tz, "default_owner": owner, "watch_home": watch_home,
           "gpu": {"backend": "auto" if gpu_found else "none"}, "disks": disks,
           "watchdog": {"empty_mem_mb": "auto"},
           "patrol": {"hosts_file": "hosts.tsv", "expect_file": "expect.tsv", "out_dir": "patrol_out"},
           "up": {"code_dir": "~/boobook/code"}}
    if any(g["display"] or (det["wsl"] and g["mem_mb"] > 300) for g in det["gpu"]["gpus"]):
        cfg["watchdog"]["idle_util"] = 25          # a desktop keeps utilization above 5 % now and then
        cfg["patrol"]["idle_util"] = 25
    return cfg


def write_new(path, text, wrote, kept):
    if os.path.exists(path):
        kept.append(path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "x", encoding="utf-8") as f:
        f.write(text)
    wrote.append(path)


def link_user_config(cfg_path):
    """~/.config/boobook/config.json -> this config, only when nothing is there yet. -> the link or None."""
    uc = C.user_config_path()
    if os.path.lexists(uc):
        return None
    try:
        os.makedirs(os.path.dirname(uc), exist_ok=True)
        os.symlink(os.path.abspath(cfg_path), uc)
        return uc
    except OSError:
        return None


def run(a, det=None, inp=input, out=sys.stdout):
    det = det or D.detect()
    interactive = not a.yes and sys.stdin.isatty() if inp is input else not a.yes
    lang = a.lang or "en"      # English unless the user asks for another language (--lang zh)
    L = {"lang": lang}
    T = lambda k, **kw: t(L, k, **kw)   # noqa: E731
    tz = a.tz or det["tz"]
    if not tz:
        print(T("init_no_tz"), file=sys.stderr)
        return 2
    C._load_zone(tz)
    deploy = os.path.abspath(os.path.expanduser(a.dir))
    g = det["gpu"]
    gpu_found = bool(g["smi"] and g["gpus"] and not g["error"])
    print(T("init_detected", system=det["system"] + (" (WSL)" if det["wsl"] else ""), tz=tz, lang=lang,
            gpus=", ".join("%d %s" % (x["index"], x["name"]) for x in g["gpus"]) or T("init_no_gpu")), file=out)
    if not gpu_found:
        print(T("init_no_gpu_hint"), file=out)

    watch_home = ask(T("init_q_home"), "~/boobook/watch", interactive, inp, out)
    root_mount = "/"
    home_mount = D.mount_of(watch_home)
    default_disk = "1500" if home_mount == root_mount else "1500,5000"
    disk_ans = ask(T("init_q_disk", home_mount=home_mount), default_disk, interactive, inp, out)
    nums = [int(x) for x in disk_ans.replace(" ", "").split(",") if x.strip().isdigit()] or [1500]
    disks = {"/": nums[0]}
    if home_mount != root_mount:
        disks[home_mount] = nums[1] if len(nums) > 1 else 5000
    hosts = ask(T("init_q_hosts"), "local" if gpu_found or det["system"] == "Linux" else "", interactive, inp, out)
    owner = ask(T("init_q_owner"), det["user"] or "me", interactive, inp, out)

    cfg = build_config(det, lang, tz, owner, watch_home, disks, gpu_found)
    wrote, kept = [], []
    cfg_path = os.path.join(deploy, "boobook.json")
    write_new(cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", wrote, kept)
    host_rows = "".join("%s\tyes\t%s\n" % (h.strip(), T("init_host_note_local") if h.strip() == "local" else "")
                        for h in hosts.split(",") if h.strip())
    write_new(os.path.join(deploy, "hosts.tsv"), T("init_hosts_head") + "\n" + host_rows, wrote, kept)
    write_new(os.path.join(deploy, "expect.tsv"), T("init_expect_head") + "\nhost\tchain\thome\tplan_end\towner\tnote\n",
              wrote, kept)
    step_py = os.path.join(deploy, "plans", "hello_step.py")
    write_new(step_py, HELLO_STEP, wrote, kept)
    plan = hello_plan(deploy, owner, [0] if gpu_found else [], step_py)
    write_new(os.path.join(deploy, "plans", "hello.json"), json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
              wrote, kept)
    write_new(os.path.join(deploy, "README.txt"), T("init_readme", dir=deploy) + "\n", wrote, kept)
    link = link_user_config(cfg_path)

    for p in wrote:
        print(T("init_wrote", path=p), file=out)
    for p in kept:
        print(T("init_kept", path=p), file=out)
    if link:
        print(T("init_linked", link=link, path=cfg_path), file=out)

    # doctor, with the config just written
    full = C.load(cfg_path)
    lines, _ = D.report(full, det, cfg_path)
    print("\n" + "\n".join(lines), file=out)

    # optional features: listed, all off; one question
    print("\n" + T("init_optional_head"), file=out)
    for i, f in enumerate(OPTIONAL_FEATURES, 1):
        print("  %d. %s — %s (%s)" % (i, f["key"], T("feat_" + f["key"]), f["doc"]), file=out)
    pick = ask(T("init_q_optional"), "", interactive, inp, out)
    chosen = [OPTIONAL_FEATURES[int(x) - 1] for x in pick.replace(" ", "").split(",")
              if x.isdigit() and 1 <= int(x) <= len(OPTIONAL_FEATURES)]
    if chosen and cfg_path in wrote:
        with open(cfg_path, encoding="utf-8") as fh:
            raw = json.load(fh)
        for f in chosen:
            if f["switch"]:
                sec, key = f["switch"]
                raw.setdefault(sec, {})[key] = f["on"]
                print(T("init_feature_on", key=f["key"], sec=sec, k=key), file=out)
            else:
                print(T("init_feature_doc", key=f["key"], doc=f["doc"]), file=out)
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    print("\n" + T("init_next", plan=os.path.join(deploy, "plans", "hello.json"),
                   board=os.path.join(deploy, "patrol_out", "board.md"), conf=cfg_path), file=out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook init", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", nargs="?", default="~/boobook-deploy")
    ap.add_argument("--yes", "-y", action="store_true", help="take every default, ask nothing")
    ap.add_argument("--tz", help="IANA zone instead of this computer's, e.g. Europe/Madrid")
    ap.add_argument("--lang", choices=["en", "zh"])
    a = ap.parse_args(argv)
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
