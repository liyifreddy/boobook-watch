#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scan a tree for things that must never be published: addresses, key material, tokens,
real machine names and internal workflow marks.

  python3 tools/privacy_scan.py [ROOT]          exit 0 = clean, 1 = findings (printed as file:line: kind)

Two kinds of checks:
  * generic patterns (IPv4 outside documentation ranges, private key blocks, public key bodies,
    key fingerprints, common token prefixes, internal task-card ids, Windows / WSL drive paths);
  * a denylist of words that are specific to the people who wrote this tool (machine names,
    platform names, internal directory names). It is stored only as salted hashes
    (tools/private_denylist.sha256), so the list itself leaks nothing. Words are compared after
    lower-casing and splitting on non-alphanumerics (1- to 3-word sequences; CJK runs as 2- to 4-char substrings).
    Add your own plain-text words, one per line, in a file outside the repo and point
    $BOOBOOK_DENYLIST at it.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys

SALT = "boobook-deny:"
HERE = os.path.dirname(os.path.abspath(__file__))
HASH_FILE = os.path.join(HERE, "private_denylist.sha256")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "patrol_out", "dist", "build"}
DOC_NETS = ("127.", "0.0.0.0", "192.0.2.", "198.51.100.", "203.0.113.", "255.255.255.")

PATTERNS = [
    ("ipv4", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
    ("private_key", re.compile("-----BEGIN [A-Z ]*" + "PRIVATE KEY-----")),
    ("public_key_body", re.compile(r"(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp\d+) AAAA[0-9A-Za-z+/]{16,}")),
    ("key_fingerprint", re.compile(r"SHA256:[0-9A-Za-z+/]{40,}")),
    ("token", re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|xox[abp]-|AKIA)[0-9A-Za-z_\-]{12,}")),
    ("key_file_name", re.compile(r"\bid_(?:rsa|dsa|ecdsa|ed25519)\b")),
    ("machine_name_shape", re.compile(r"\bbox[A-Z]?\d{2,}\b")),
    ("task_card_id", re.compile("[一-鿿][A-Z]{0,2}-\\d{3}")),
    ("drive_path", re.compile(r"/mnt/[a-z]/|\b[A-Z]:\\\\")),
]


# The maintainer's public account name (hash only): allowed in the publishing files below and nowhere else.
PUBLIC_HANDLES = {"4462d8ef777ae3b8ac4f0ab0"}
PUBLIC_FILES = {"LICENSE", "pyproject.toml", "RELEASING.md"}   # whole file
PUBLIC_LINK_FILES = re.compile(r"^README[^/]*\.md$")           # only lines with a github.com link


def public_allow(rel, line, public):
    """Hashes of denylisted words this line of the file at repo-relative path rel may contain."""
    if rel in PUBLIC_FILES or (PUBLIC_LINK_FILES.match(rel) and "github.com/" in line):
        return public
    return frozenset()


def h(term):
    return hashlib.sha256((SALT + term).encode("utf-8")).hexdigest()[:24]


def norm_terms(term):
    """A denylist entry -> the normalised form it is compared in."""
    term = term.strip().lower()
    if re.search("[一-鿿]", term):
        return term
    return " ".join(w for w in re.split(r"[^a-z0-9]+", term) if w)


def load_denylist():
    hashes = set()
    try:
        with open(HASH_FILE, encoding="utf-8") as f:
            hashes |= {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")}
    except OSError:
        pass
    extra = os.environ.get("BOOBOOK_DENYLIST")
    if extra:
        with open(extra, encoding="utf-8") as f:
            hashes |= {h(norm_terms(ln)) for ln in f if ln.strip() and not ln.startswith("#")}
    return hashes


def line_grams(line):
    words = [w for w in re.split(r"[^a-z0-9]+", line.lower()) if w]
    for n in (1, 2, 3):
        for i in range(len(words) - n + 1):
            yield " ".join(words[i:i + n])
    for run in re.findall("[一-鿿]+", line):
        for n in (2, 3, 4):
            for i in range(len(run) - n + 1):
                yield run[i:i + n]


def ip_ok(s):
    parts = s.split(".")
    if any(int(p) > 255 for p in parts):
        return True          # not an address (a version string or similar)
    return s.startswith(DOC_NETS)


def scan_text(text, deny, rel=None, public=frozenset()):
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        allow = public_allow(rel, line, public) if rel is not None else frozenset()
        for kind, rx in PATTERNS:
            for m in rx.finditer(line):
                if kind == "ipv4" and ip_ok(m.group(0)):
                    continue
                out.append((no, kind))
        if deny and any(h(g) in deny and h(g) not in allow for g in line_grams(line)):
            out.append((no, "denylisted_word"))
    return out


def scan_tree(root, deny=None, public=None):
    deny = load_denylist() if deny is None else deny
    public = PUBLIC_HANDLES if public is None else public
    found = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for fn in files:
            if fn == ".git":        # a git worktree's ".git" is a file pointing at the main repository
                continue
            p = os.path.join(d, fn)
            if os.path.abspath(p) == os.path.abspath(HASH_FILE):
                continue
            try:
                with open(p, "rb") as f:
                    raw = f.read()
            except OSError:
                continue
            if b"\0" in raw[:4096]:
                continue
            rel = os.path.relpath(p, root)
            for no, kind in scan_text(raw.decode("utf-8", "replace"), deny, rel, public):
                found.append((rel, no, kind))
        for fn in dirs + files:   # names count too
            for no, kind in scan_text(fn, deny):
                found.append((os.path.relpath(os.path.join(d, fn), root), 0, kind + "_in_name"))
    return found


def main(argv):
    if argv[:1] == ["--hash"]:   # helper for maintainers: print the hash line for a word
        for term in argv[1:]:
            print(h(norm_terms(term)))
        return 0
    root = argv[0] if argv else os.path.dirname(HERE)
    found = scan_tree(root)
    for p, no, kind in found:
        print("%s:%d: %s" % (p, no, kind))
    print("privacy scan: %d finding(s) in %s" % (len(found), root))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
