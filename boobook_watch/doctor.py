"""`boobook doctor`: one screen that says whether this computer can run boobook, and what will not work.

Checks Python, the platform, nvidia-smi, whether GPU processes can be listed (WSL / containers cannot),
displays on the GPUs, disks, the time zone and the config that would be used. Read-only.
Exit code: 0 = nothing blocks, 1 = something blocks (a ⛔ line).
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "boobook_watch"

from . import config as C          # noqa: E402
from .i18n import t                # noqa: E402


def is_wsl(version_file="/proc/version"):
    try:
        with open(version_file, encoding="utf-8", errors="replace") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def detect_gpus(runner=subprocess.run, which=shutil.which):
    """-> {"smi": bool, "gpus": [{index, name, mem_total_mb, mem_mb, display}], "apps_visible": bool|None, "error": str|None}."""
    out = {"smi": bool(which("nvidia-smi")), "gpus": [], "apps_visible": None, "error": None}
    if not out["smi"]:
        return out
    try:
        r = runner(["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,display_active",
                    "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            out["error"] = (r.stderr or r.stdout or "").strip()[-200:] or "rc %d" % r.returncode
            return out
        for ln in r.stdout.strip().splitlines():
            f = [x.strip() for x in ln.split(",")]
            if len(f) < 4:
                continue
            try:
                out["gpus"].append({"index": int(f[0]), "name": f[1], "mem_total_mb": int(float(f[2])),
                                    "mem_mb": int(float(f[3])),
                                    "display": len(f) > 4 and f[4].lower() in ("enabled", "yes", "1")})
            except ValueError:
                continue
        r = runner(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"],
                   capture_output=True, text=True, timeout=30)
        listed = bool((r.stdout or "").strip()) if r.returncode == 0 else False
        used = any(g["mem_mb"] > 0 for g in out["gpus"])
        out["apps_visible"] = listed or not used
    except (OSError, subprocess.TimeoutExpired) as e:
        out["error"] = str(e)
    return out


def detect(runner=subprocess.run, which=shutil.which, environ=None):
    environ = os.environ if environ is None else environ
    sysname = platform.system()
    return {"python": sys.version_info[:3], "system": sysname, "wsl": sysname == "Linux" and is_wsl(),
            "tz": C.detect_local_tz(environ), "lang": "zh" if (environ.get("LANG") or "").lower().startswith("zh") else "en",
            "user": environ.get("USER") or environ.get("LOGNAME") or "", "gpu": detect_gpus(runner, which)}


def disk_free_mb(path):
    p = os.path.expanduser(path)
    while p and not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    try:
        st = os.statvfs(p)
        return st.f_bavail * st.f_frsize // (1024 * 1024), p
    except OSError:
        return None, p


def mount_of(path):
    p = os.path.realpath(os.path.expanduser(path))
    while not os.path.exists(p):
        p = os.path.dirname(p)
    while not os.path.ismount(p):
        p = os.path.dirname(p)
    return p


def report(cfg, info, cfg_path=None):
    """-> (lines, blocked)."""
    T = lambda k, **kw: t(cfg, k, **kw)   # noqa: E731
    lines, blocked = [], False
    py = ".".join(str(x) for x in info["python"])
    if tuple(info["python"][:2]) >= (3, 9):
        lines.append("✅ " + T("doc_python_ok", v=py))
    else:
        lines.append("⛔ " + T("doc_python_old", v=py))
        blocked = True
    if info["system"] == "Linux":
        lines.append("✅ " + T("doc_linux", wsl=" (WSL)" if info["wsl"] else ""))
    else:
        lines.append("⚠️ " + T("doc_not_linux", system=info["system"]))
    g = info["gpu"]
    if not g["smi"]:
        lines.append("⚠️ " + T("doc_no_smi"))
    elif g["error"]:
        lines.append("⚠️ " + T("doc_smi_failed", err=g["error"]))
    else:
        desc = ", ".join("%d %s (%d GB)" % (x["index"], x["name"], round(x["mem_total_mb"] / 1024)) for x in g["gpus"])
        lines.append("✅ " + T("doc_gpus", n=len(g["gpus"]), desc=desc or "-"))
        if g["apps_visible"] is False:
            lines.append("⚠️ " + T("doc_apps_hidden"))
        for x in g["gpus"]:
            if x["display"] or (info["wsl"] and x["mem_mb"] > 300):
                lines.append("⚠️ " + T("doc_display", i=x["index"], mb=x["mem_mb"]))
    if info["tz"]:
        lines.append("✅ " + T("doc_tz", tz=cfg.get("display_tz") or info["tz"]))
    else:
        lines.append("⚠️ " + T("doc_tz_unknown"))
    home = cfg.get("watch_home") or "~/boobook/watch"
    free, at = disk_free_mb(home)
    if free is None:
        lines.append("⛔ " + T("doc_disk_bad", path=home))
        blocked = True
    else:
        lines.append("✅ " + T("doc_disk", path=home, mount=mount_of(home), gb=free // 1024))
    if cfg_path:
        lines.append("✅ " + T("doc_config", path=cfg_path))
        for k in ("hosts_file", "expect_file"):
            f = cfg["patrol"].get(k)
            if f and not os.path.exists(f) and not (k == "hosts_file" and cfg["patrol"].get("hosts_cmd")):
                lines.append("⚠️ " + T("doc_missing_file", key=k, path=f))
    else:
        lines.append("⚠️ " + T("doc_no_config"))
    return lines, blocked


def host_report(cfg, hosts, runner=subprocess.run):
    """`doctor --host H`: is the code on H complete (package, up.files) and the same as on this computer?"""
    from . import deploy as D
    T = lambda k, **kw: t(cfg, k, **kw)   # noqa: E731
    lines, blocked = [], False
    for b in D.check_entries(cfg):
        lines.append("\u26d4 " + b)
        blocked = True
    for h in hosts:
        try:
            ok, last, sha, missing = D.doctor_host(cfg, h, runner)
        except (OSError, subprocess.SubprocessError) as e:
            lines.append("\u26d4 " + T("doc_host_unreachable", host=h, err=e))
            blocked = True
            continue
        if ok:
            lines.append("\u2705 " + T("doc_host_ok", host=h, sha=sha))
            continue
        blocked = True
        for p in missing:
            lines.append("\u26d4 " + T("doc_host_missing", host=h, path=p))
        if last != sha:
            lines.append("\u26a0\ufe0f " + T("doc_host_stale", host=h, last=last or "-", sha=sha))
        lines.append("   " + T("doc_host_fix", host=h))
    return lines, blocked


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boobook doctor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--host", action="append", default=[],
                    help="also check the deploy on this machine (ssh): package and up.files present, same as here")
    a = ap.parse_args(argv)
    path = C.find_config(a.config)
    cfg = C.load(path)
    if a.host:
        lines, blocked = host_report(cfg, a.host)
        print("\n".join(lines))
        return 1 if blocked else 0
    lines, blocked = report(cfg, detect(), cfg.get("_path"))
    print("\n".join(lines))
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
