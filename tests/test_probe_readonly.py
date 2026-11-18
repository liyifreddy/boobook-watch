"""The probe may look, never touch. Enforced two ways:
1. static: scan probe.py's syntax tree for anything that writes, deletes, signals or starts processes;
2. dynamic: run it on a fake chain tree with fake tools on PATH and prove nothing changed.
Both checks are first fed a deliberately bad input and must go red."""
import ast
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import unittest

from helpers import ROOT, tmpdir

PROBE = os.path.join(ROOT, "boobook_watch", "probe.py")
DANGEROUS_MODULE_CALLS = {
    "os": {"remove", "unlink", "rename", "replace", "rmdir", "removedirs", "makedirs", "mkdir", "chmod", "chown",
           "truncate", "symlink", "link", "utime", "killpg", "system", "popen", "fork", "setsid", "setpgid", "nice",
           "execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp", "spawnv", "spawnve", "write", "open",
           "putenv", "chdir"},
    "shutil": {"rmtree", "move", "copy", "copy2", "copyfile", "copytree", "chown"},
    "subprocess": {"Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"},
    "signal": {"signal", "alarm", "pthread_kill"},
}
FORBIDDEN_NAMES = {"eval", "exec", "__import__", "compile"}
READ_MODES = {"r", "rb", "rt"}


def readonly_violations(src):
    """-> list of 'line: problem' for anything in src that could change the machine."""
    tree = ast.parse(src)
    out = []
    funcs = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                funcs[id(sub)] = node.name
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id in FORBIDDEN_NAMES:
            out.append("%d: %s()" % (node.lineno, f.id))
        if isinstance(f, ast.Name) and f.id == "open":
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            modes = []
            if mode is None:
                modes = ["r"]
            elif isinstance(mode, ast.Constant):
                modes = [mode.value]
            elif isinstance(mode, ast.IfExp) and isinstance(mode.body, ast.Constant) and isinstance(mode.orelse, ast.Constant):
                modes = [mode.body.value, mode.orelse.value]
            if not modes or any(m not in READ_MODES for m in modes):
                out.append("%d: open() with a non-read mode" % node.lineno)
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            mod, attr = f.value.id, f.attr
            if attr in DANGEROUS_MODULE_CALLS.get(mod, ()):
                out.append("%d: %s.%s()" % (node.lineno, mod, attr))
            if mod == "os" and attr == "kill":
                sig = node.args[1] if len(node.args) > 1 else None
                if not (isinstance(sig, ast.Constant) and sig.value == 0):
                    out.append("%d: os.kill() with a real signal" % node.lineno)
            if mod == "subprocess" and attr == "run" and funcs.get(id(node)) != "run_query":
                out.append("%d: subprocess.run outside run_query" % node.lineno)
            if attr in ("write", "write_text", "write_bytes", "touch", "unlink", "rmdir", "mkdir"):
                out.append("%d: .%s()" % (node.lineno, attr))
        if isinstance(f, ast.Attribute) and f.attr in ("write", "write_text", "write_bytes", "writelines", "touch", "unlink"):
            out.append("%d: .%s()" % (node.lineno, f.attr))
        for k in node.keywords:
            if k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False):
                out.append("%d: shell=..." % node.lineno)
    return sorted(set(out))


def tree_state(root):
    st = {}
    for d, _, files in os.walk(root):
        for fn in files:
            p = os.path.join(d, fn)
            with open(p, "rb") as f:
                st[p] = (hashlib.sha256(f.read()).hexdigest(), os.stat(p).st_mtime_ns, os.stat(p).st_mode)
        st[d] = ("dir", os.stat(d).st_mtime_ns, os.stat(d).st_mode)
    return st


class StaticReadOnly(unittest.TestCase):
    def test_bad_source_goes_red(self):
        bad = textwrap.dedent('''
            import os, shutil, subprocess, signal
            open("/tmp/x", "w").write("cache")
            os.remove("/tmp/x")
            os.kill(123, signal.SIGTERM)
            shutil.rmtree("/data")
            subprocess.Popen(["touch", "x"])
            subprocess.run("rm -rf /", shell=True)
            def helper(p, m): return open(p, m)
        ''')
        v = readonly_violations(bad)
        for frag in ('open() with a non-read mode', 'os.remove', 'os.kill() with a real signal', 'shutil.rmtree',
                     'subprocess.Popen', 'shell=', 'subprocess.run outside run_query', '.write()'):
            self.assertTrue(any(frag in x for x in v), "checker missed %r in %s" % (frag, v))

    def test_probe_source_is_read_only(self):
        with open(PROBE, encoding="utf-8") as f:
            self.assertEqual(readonly_violations(f.read()), [])


class DynamicReadOnly(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.home = os.path.join(self.tmp, "watch")
        c = os.path.join(self.home, "chainA")
        os.makedirs(os.path.join(c, "pids"))
        os.makedirs(os.path.join(c, "logs"))
        # a live process that belongs to the chain: the probe must see it and must not touch it
        self.sleeper = subprocess.Popen(["sleep", "60"], start_new_session=True)
        time.sleep(0.1)
        with open("/proc/%d/stat" % self.sleeper.pid) as f:
            start = f.read().rsplit(")", 1)[1].split()[19]
        with open(os.path.join(c, "pids", "s1.pid"), "w") as f:
            f.write("%d %s\n" % (self.sleeper.pid, start))
        with open(os.path.join(c, "logs", "s1.log"), "w") as f:
            f.write("episode 3/10\n")
        st = {"schema": 2, "chain": "chainA", "state": "running", "heartbeat_epoch": int(time.time()),
              "watchdog_pid": self.sleeper.pid, "step_pid": self.sleeper.pid, "step_log": os.path.join(c, "logs", "s1.log")}
        with open(os.path.join(c, "status.json"), "w") as f:
            json.dump(st, f)
        with open(os.path.join(c, "events.log"), "w") as f:
            f.write('t · ℹ️ · registered\t{"level": "ℹ️", "kind": "register", "epoch": 1}\n')
        open(os.path.join(c, "ALL_DONE"), "w").close()
        # fake tools: nvidia-smi answers; anything else that could change the machine records that it was called
        self.bin = os.path.join(self.tmp, "fakebin")
        os.makedirs(self.bin)
        self.calls = os.path.join(self.tmp, "calls.log")      # outside the scanned tree
        for name in ("nvidia-smi", "rm", "touch", "kill", "pkill", "mv", "cp", "tee", "mkdir", "chmod", "sh", "bash"):
            body = 'echo "%s $*" >> %s\n' % (name, self.calls)
            if name == "nvidia-smi":
                body += ('case "$*" in *query-gpu*) echo "0, 37, 10240, 24000";; '
                         '*query-compute-apps*) echo "%d, 10200"; echo "999999, 500";; esac\n' % self.sleeper.pid)
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(p, 0o755)

    def tearDown(self):
        self.sleeper.kill()
        self.sleeper.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_probe(self, probe_path):
        env = {"PATH": self.bin + os.pathsep + os.environ.get("PATH", ""), "HOME": self.tmp}
        with open(probe_path, "rb") as f:
            src = f.read()
        return subprocess.run([sys.executable, "-I", "-", "--cpu-sample", "0.1", "--gpu-backend", "nvidia", self.home],
                              input=src, capture_output=True, env=env, cwd=self.tmp, timeout=60)

    def test_probe_changes_nothing(self):
        before = tree_state(self.home)
        r = self.run_probe(PROBE)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        self.assertEqual(tree_state(self.home), before, "probe changed the watched tree")
        with open(self.calls) as f:
            calls = f.read().splitlines()
        self.assertTrue(calls and all(c.startswith("nvidia-smi --query-") for c in calls), calls)
        self.assertIsNone(self.sleeper.poll(), "probe disturbed a running step")
        data = json.loads(r.stdout)
        self.assertEqual(data["gpu"][0]["util"], 37)
        self.assertEqual(data["chains"][0]["flags"], ["ALL_DONE"])
        self.assertTrue(data["chains"][0]["step_alive"])
        apps = {a["pid"]: a for a in data["gpu_apps"]}
        self.assertTrue(apps[self.sleeper.pid]["ours"], "process of a chain must be labelled ours")
        self.assertFalse(apps[999999]["visible"], "a PID we cannot see must be labelled not visible")

    def test_dynamic_check_goes_red_on_a_writing_probe(self):
        bad = os.path.join(self.tmp, "bad_probe.py")
        with open(PROBE, encoding="utf-8") as f:
            src = f.read()
        src = src.replace('    out["probe_version"] = 2',
                          '    out["probe_version"] = 2\n    open(os.path.join(homes[0], "chainA", "cache.json"), "w").write("{}")\n'
                          '    subprocess.call(["touch", os.path.join(homes[0], "x")])')
        with open(bad, "w", encoding="utf-8") as f:
            f.write(src)
        before = tree_state(self.home)
        self.run_probe(bad)
        self.assertNotEqual(tree_state(self.home), before)   # the comparison really detects writes
        with open(self.calls) as f:
            self.assertTrue(any(c.startswith("touch") for c in f.read().splitlines()))
        with open(bad, encoding="utf-8") as f:
            self.assertTrue(readonly_violations(f.read()))


if __name__ == "__main__":
    unittest.main()
