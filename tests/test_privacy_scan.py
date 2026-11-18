"""Nothing private may be in this tree. The scanner is first fed planted bad input (built at runtime
from fragments, so this file itself stays clean) and must flag every kind; then the repo must be clean."""
import os
import shutil
import sys
import unittest

from helpers import ROOT, tmpdir

sys.path.insert(0, os.path.join(ROOT, "tools"))
import privacy_scan as S  # noqa: E402


def planted():
    ip = ".".join(["10", "23", "45", "67"])
    return {
        "ipv4": "HostName %s" % ip,
        "private_key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
        "public_key_body": "ssh-" + "ed25519 AAAA" + "C3NzaC1lZDI1NTE5AAAAIExampleExample",
        "key_fingerprint": "SHA256:" + "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
        "token": "gh" + "p_" + "abcdefghijklmnop1234",
        "key_file_name": "IdentityFile ~/.ssh/id" + "_ed25519",
        "machine_name_shape": "ssh " + "box" + "Q07",
        "task_card_id": "see card " + "实" + "-042",
        "drive_path": "/mnt" + "/g/Work/x",
    }


class Scanner(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_every_kind_goes_red(self):
        for kind, text in planted().items():
            found = {k for _, k in S.scan_text(text, set())}
            self.assertIn(kind, found, "scanner missed %s in %r" % (kind, text))

    def test_denylist_by_hash_and_by_env_file(self):
        word = "zorblax" + "-node"                   # a made-up private name
        deny = {S.h(S.norm_terms(word))}
        self.assertEqual([k for _, k in S.scan_text("ssh Zorblax_Node uptime", deny)], ["denylisted_word"])
        self.assertEqual(S.scan_text("ssh zorblax uptime", deny), [])
        f = os.path.join(self.tmp, "deny.txt")
        with open(f, "w") as fh:
            fh.write(word + "\n")
        os.environ["BOOBOOK_DENYLIST"] = f
        try:
            self.assertIn(S.h(S.norm_terms(word)), S.load_denylist())
        finally:
            del os.environ["BOOBOOK_DENYLIST"]

    def test_cjk_denylist(self):
        word = "测试机"                  # made-up
        deny = {S.h(S.norm_terms(word))}
        self.assertTrue(S.scan_text("这是" + word + "上的", deny))

    def test_planted_tree_goes_red(self):
        os.makedirs(os.path.join(self.tmp, "docs"))
        with open(os.path.join(self.tmp, "docs", "notes.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(planted().values()) + "\n")
        kinds = {k for _, _, k in S.scan_tree(self.tmp, set())}
        self.assertTrue(set(planted()) <= kinds, kinds)

    def test_documentation_addresses_are_fine(self):
        self.assertEqual(S.scan_text("connect to 192.0.2.10 or 127.0.0.1; version 1.2.3.400", set()), [])

    def test_public_handle_only_in_publishing_files(self):
        deny = {S.h("zorblax"), S.h("home")}
        public = {S.h("zorblax")}
        files = {
            "LICENSE": "Copyright (c) 2026 zorblax\n",
            "pyproject.toml": 'authors = [{ name = "zorblax" }]\n',
            "RELEASING.md": "Owner: zorblax\n",
            "README.md": "[badge](https://github.com/zorblax/x)\nask zorblax\n",
            "README.zh-CN.md": "[badge](https://github.com/zorblax/x)\n",
            "docs/config.md": "https://github.com/zorblax/x\n",
            "boobook_watch/x.py": "OWNER = 'zorblax'\n",
            "RELEASING2.md": "Owner: zorblax\n",
        }
        for rel, text in files.items():
            p = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        with open(os.path.join(self.tmp, "LICENSE"), "a", encoding="utf-8") as f:
            f.write("see /home/zorblax\n")     # other denylisted words stay red even in an allowed file
        found = sorted((r, n) for r, n, k in S.scan_tree(self.tmp, deny, public))
        self.assertEqual(found, [("LICENSE", 2), ("README.md", 2), ("RELEASING2.md", 1),
                                 ("boobook_watch/x.py", 1), ("docs/config.md", 1)])
        # without the allowance every file is red
        self.assertEqual(len({r for r, _, _ in S.scan_tree(self.tmp, deny, set())}), len(files))

    def test_repo_is_clean(self):
        found = S.scan_tree(ROOT)
        self.assertEqual(found, [], "private data in the repo:\n" + "\n".join("%s:%d: %s" % x for x in found))


if __name__ == "__main__":
    unittest.main()
