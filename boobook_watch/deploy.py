#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Send the code to a machine as ONE packed stream over ONE ssh (used by `boobook up`; checked by `boobook doctor --host`).

What goes over:
  * the boobook_watch package -> <up.code_dir>/boobook_watch/
  * every entry of up.files ({"from": local file or directory, "to": remote path}), e.g. the intake protocol
    scripts the intake check runs (~/boobook/proto). "from" is relative to the directory of the config file.
  * the plan and the machine config of this chain -> <up.code_dir>/plans/

Before sending, one short ssh asks the machine for the hash of what it got last time and which deployed paths
are missing. A deployed path is every file the package and up.files put there: for a directory in up.files each
file in it is checked, not only the directory. If the hash is the same and nothing is missing, only the plan and its
config are sent; otherwise the package and up.files go too (so a file deleted on the machine, also one inside a
deployed directory, is put back on the spot). The packed stream is
unpacked in a temporary directory there and copied into place, then the new hash is written to
<up.code_dir>/.boobook_pack.sha. One line says what was sent, how big and how long it took.
"""
from __future__ import annotations

import hashlib
import io
import os
import shlex
import tarfile
import time

SHA_FILE = ".boobook_pack.sha"
SKIP_DIRS = ("__pycache__",)
SKIP_EXT = (".pyc", ".pyo")


def base_dir(cfg):
    p = cfg.get("_path")
    return os.path.dirname(p) if p else os.getcwd()


def remote_path(path):
    """Shell form of a remote path: '~/x' -> "$HOME"/'x'; a relative path is relative to the remote home (like scp)."""
    if path in ("~", "~/"):
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    if path.startswith("/"):
        return shlex.quote(path)
    return '"$HOME"/' + shlex.quote(path)


def arc_root(path):
    """Where a remote path lives inside the stream: H/<rel> (under the remote home) or A/<abs> (absolute)."""
    p = path.rstrip("/") or "/"
    if p == "~":
        return "H"
    if p.startswith("~/"):
        return "H/" + p[2:]
    if p.startswith("/"):
        return "A" + p
    return "H/" + p


def _walk(src):
    """Sorted (relative path, absolute path) of every file under src (a file gives itself with rel '')."""
    if os.path.isfile(src):
        return [("", src)]
    out = []
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(SKIP_EXT):
                continue
            full = os.path.join(root, f)
            out.append((os.path.relpath(full, src), full))
    return out


def entries(cfg):
    """[(remote_path, local_source)] of the code that is sent: the package first, then up.files."""
    up = cfg.get("up") or {}
    code = up.get("code_dir") or "~/boobook/code"
    pkg = os.path.dirname(os.path.abspath(__file__))
    out = [(code.rstrip("/") + "/boobook_watch", pkg)]
    base = base_dir(cfg)
    for x in up.get("files") or []:
        src = os.path.expanduser(str(x.get("from") or ""))
        if not os.path.isabs(src):
            src = os.path.join(base, src)
        out.append((str(x.get("to") or "").rstrip("/"), src))
    return out


def check_entries(cfg):
    """-> list of problems with up.files (a missing local source, an empty target)."""
    bad = []
    for to, src in entries(cfg)[1:]:
        if not to:
            bad.append("up.files: an entry has no \"to\"")
        elif not os.path.exists(src):
            bad.append("up.files: %s does not exist on this computer" % src)
    return bad


def code_files(cfg):
    """[(arcname, local file)] of the package and up.files, in a stable order."""
    out = []
    for to, src in entries(cfg):
        root = arc_root(to)
        for rel, full in _walk(src):
            out.append((root + ("/" + rel.replace(os.sep, "/") if rel else ""), full))
    return out


def code_hash(cfg, files=None):
    h = hashlib.sha256()
    for arc, full in (files if files is not None else code_files(cfg)):
        h.update(arc.encode("utf-8") + b"\0")
        with open(full, "rb") as f:
            h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()[:16]


def must_exist(cfg):
    """Remote paths a complete deploy has: the package's __init__.py and every file of every up.files entry
    (a directory entry gives each file in it, so one deleted inside it is noticed)."""
    code = (cfg.get("up") or {}).get("code_dir") or "~/boobook/code"
    out = [code.rstrip("/") + "/boobook_watch/__init__.py"]
    for to, src in entries(cfg)[1:]:
        if not to:
            continue
        files = _walk(src) if os.path.exists(src) else []
        if not files or os.path.isfile(src):
            out.append(to)
        else:
            out.extend(to + "/" + rel.replace(os.sep, "/") for rel, _ in files)
    return out


def probe_cmd(cfg):
    """One short remote command: make the plans dir, print the last hash, then MISSING <path> per missing path."""
    code = (cfg.get("up") or {}).get("code_dir") or "~/boobook/code"
    parts = ["mkdir -p %s/plans" % remote_path(code),
             "cat %s/%s 2>/dev/null; echo" % (remote_path(code), SHA_FILE)]
    for p in must_exist(cfg):
        parts.append("[ -e %s ] || echo MISSING %s" % (remote_path(p), shlex.quote(p)))
    return " ; ".join(parts) + " ; true"


def parse_probe(text):
    """-> (last hash or '', [missing remote paths])."""
    lines = (text or "").splitlines()
    sha = lines[0].strip() if lines and not lines[0].startswith("MISSING ") else ""
    missing = [ln[8:].strip() for ln in lines if ln.startswith("MISSING ")]
    return sha, missing


def build(cfg, extra, with_code):
    """-> (gzip tar bytes, number of files). extra = [(remote path, local file)] always sent (plan, config)."""
    buf = io.BytesIO()
    n = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        items = (code_files(cfg) if with_code else []) + [(arc_root(to), src) for to, src in extra]
        for arc, full in items:
            ti = tf.gettarinfo(full, arcname=arc)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            with open(full, "rb") as f:
                tf.addfile(ti, f)
            n += 1
    return buf.getvalue(), n


def unpack_cmd(cfg, sha=None):
    """Remote side: unpack in a temp dir, copy into place, write the new hash."""
    code = (cfg.get("up") or {}).get("code_dir") or "~/boobook/code"
    s = ('set -e; d=$(mktemp -d); trap \'rm -rf "$d"\' EXIT; tar xzf - -C "$d"; '
         'if [ -d "$d/H" ]; then cp -a "$d/H/." "$HOME"/; fi; '
         'if [ -d "$d/A" ]; then cp -a "$d/A/." /; fi')
    if sha:
        s += "; printf %%s %s > %s/%s" % (shlex.quote(sha), remote_path(code), SHA_FILE)
    return s


def send(cfg, host, extra, runner, timeout, say=print, t=None):
    """Probe, then one packed ssh. -> dict(sent_code, files, bytes, secs, missing). Raises what runner raises."""
    ssh = list(cfg["patrol"]["ssh"])
    t0 = time.time()
    r = runner(ssh + [host, probe_cmd(cfg)], check=True, capture_output=True, text=True, timeout=timeout)
    last, missing = parse_probe(getattr(r, "stdout", "") or "")
    files = code_files(cfg)
    sha = code_hash(cfg, files)
    with_code = bool(missing) or last != sha
    data, n = build(cfg, extra, with_code)
    runner(ssh + [host, unpack_cmd(cfg, sha if with_code else None)], check=True, input=data, timeout=timeout)
    res = {"sent_code": with_code, "files": n, "bytes": len(data), "secs": time.time() - t0, "missing": missing,
           "sha": sha}
    if t:
        if missing:
            say(t("up_pack_missing", host=host, paths=", ".join(missing)))
        key = "up_pack_sent" if with_code else "up_pack_skipped"
        say(t(key, host=host, n=n, kb=len(data) / 1024, s=res["secs"], sha=sha))
    return res


def doctor_host(cfg, host, runner, timeout=60):
    """-> (ok, last hash, local hash, missing): is the deploy on HOST complete and the same as this computer's?"""
    ssh = list(cfg["patrol"]["ssh"])
    r = runner(ssh + [host, probe_cmd(cfg).replace("mkdir -p", "true", 1)], capture_output=True, text=True,
               timeout=timeout)
    if getattr(r, "returncode", 0) != 0:
        raise OSError((getattr(r, "stderr", "") or "ssh rc %s" % r.returncode).strip())
    last, missing = parse_probe(r.stdout or "")
    sha = code_hash(cfg)
    return (not missing and last == sha), last, sha, missing
