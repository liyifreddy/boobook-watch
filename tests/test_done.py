"""boobook-done: any ONE terminal flag ends a chain; STOP is only a request; exit 0 / 1 / 2."""
import os
import subprocess
import sys
import tempfile
import unittest

from helpers import ROOT, make_cfg
from boobook_watch import done as D


class Done(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg, self.path = make_cfg(self.tmp)
        self.d = os.path.join(self.cfg["watch_home"], "c1")
        os.makedirs(self.d)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "bin", "boobook-done"), "--config", self.path, *args],
                              capture_output=True, text=True)

    def touch(self, name):
        open(os.path.join(self.d, name), "w").close()

    def test_not_yet_and_stop_is_not_end(self):
        self.assertEqual(self.run_cli("c1").returncode, 1)
        self.touch("STOP")
        self.touch("DISK_LOW")
        self.assertEqual(self.run_cli("c1").returncode, 1, "STOP is a request, not an end")

    def test_each_terminal_flag_alone_ends(self):
        for f in D.TERMINAL:
            for g in D.TERMINAL:
                p = os.path.join(self.d, g)
                if os.path.exists(p):
                    os.remove(p)
            self.touch(f)
            r = self.run_cli("c1", "-v")
            self.assertEqual(r.returncode, 0, f)
            self.assertIn(f, r.stdout)

    def test_no_chain_dir(self):
        r = self.run_cli("nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("nope", r.stderr)

    def test_home_flag(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, "c2"))
        open(os.path.join(other, "c2", "ALL_DONE"), "w").close()
        self.assertEqual(self.run_cli("c2", "--home", other).returncode, 0)


if __name__ == "__main__":
    unittest.main()
