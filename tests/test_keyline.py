"""The relay key may run the read-only probe and nothing else. The forced command is exercised
with bash and a fake $SSH_ORIGINAL_COMMAND; no ssh, no machines."""
import os
import shutil
import subprocess
import unittest

from helpers import make_cfg, tmpdir

from boobook_watch import relay as R


class ForcedCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.fakepy = os.path.join(self.tmp, "fakepy")
        self.mark = os.path.join(self.tmp, "ran")
        with open(self.fakepy, "w") as f:
            f.write('#!/bin/bash\nprintf "%%s\\n" "$@" > %s\n' % self.mark)
        os.chmod(self.fakepy, 0o755)
        self.cmd = R.forced_command(self.fakepy, "/opt/boobook/probe.py", "/data/")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_as(self, orig):
        env = dict(os.environ)
        env.pop("SSH_ORIGINAL_COMMAND", None)
        if orig is not None:
            env["SSH_ORIGINAL_COMMAND"] = orig
        return subprocess.run(["bash", "-c", self.cmd], env=env, capture_output=True, text=True, cwd=self.tmp)

    def ran(self):
        if not os.path.exists(self.mark):
            return None
        with open(self.mark) as f:
            return f.read().split("\n")[:-1]

    def test_allowed(self):
        r = self.run_as("probe /data/boobook/watch /data/other/watch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ran(), ["-I", "/opt/boobook/probe.py", "/data/boobook/watch", "/data/other/watch"])

    def test_refused(self):
        evil = os.path.join(self.tmp, "pwned")
        for orig in [None, "", "id", "python3 -", "probe;id", "probe; id", "probe /etc", "probe /",
                     "probe /data/../../etc", "probe /data/a;id", "probe /data/a|id", "probe /data/*",
                     "probe $(touch %s)" % evil, "probe `touch %s`" % evil, "probe\ntouch %s" % evil,
                     "probe /data/a\nid", "probe /data/a&&touch %s" % evil, "touch %s" % evil, "probex",
                     "bash -c 'touch %s'" % evil, "probe /data/a$IFS/etc", "probe --cpu-sample 9"]:
            r = self.run_as(orig)
            self.assertEqual(r.returncode, 126, "%r was not refused: %s" % (orig, r.stderr))
            self.assertIn("boobook key: refused", r.stderr)
            self.assertIsNone(self.ran(), "%r ran the probe" % orig)
            self.assertFalse(os.path.exists(evil), "%r executed a command" % orig)

    def test_refusal_check_goes_red_on_an_open_command(self):
        self.cmd = 'exec bash -c "$SSH_ORIGINAL_COMMAND"'      # what an unrestricted key amounts to
        r = self.run_as("id")
        self.assertNotEqual(r.returncode, 126)

    def test_key_line(self):
        cfg, _ = make_cfg(self.tmp)
        pub = "ssh-ed25519 AAAA-EXAMPLE-NOT-A-KEY relay@example"
        ln = R.key_line(pub, cfg)
        self.assertTrue(ln.startswith('command="'))
        self.assertTrue(ln.endswith(" " + pub))
        for o in ("no-port-forwarding", "no-agent-forwarding", "no-pty", "no-X11-forwarding", "no-user-rc"):
            self.assertIn(o, ln)
        self.assertEqual(ln.count("\n"), 0)
        inner = ln[len('command="'):ln.index('",no-port-forwarding')]
        r = cfg["relay"]
        self.assertEqual(inner.replace('\\"', '"'), R.forced_command(r["python"], r["probe_path"], r["allowed_root"]))
        with self.assertRaises(ValueError):
            R.key_line("ssh-ed25519 AAAA x\nssh-ed25519 BBBB y", cfg)
        with self.assertRaises(ValueError):
            R.forced_command("/usr/bin/python3; id", "/opt/p.py", "/data/")


if __name__ == "__main__":
    unittest.main()
