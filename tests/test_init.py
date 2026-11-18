"""boobook init / doctor / the boobook entry point: a clean HOME, a detected (fake) computer, --yes."""
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace

import helpers  # noqa: F401  (puts the repo on sys.path)

from boobook_watch import cli, config as C, doctor as D, i18n, init as I, watchdog as W


def det(gpus=None, wsl=True, smi=True, apps_visible=False):
    gpus = [{"index": 0, "name": "RTX Test", "mem_total_mb": 8188, "mem_mb": 1900, "display": False}] if gpus is None else gpus
    return {"python": (3, 12, 0), "system": "Linux", "wsl": wsl, "tz": "America/Chicago", "lang": "en", "user": "sam",
            "gpu": {"smi": smi, "gpus": gpus, "apps_visible": apps_visible, "error": None}}


class Init(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="boobook_init_")
        self.env = dict(os.environ)
        os.environ["HOME"] = self.tmp
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self.tmp, ".config")
        os.environ.pop("BOOBOOK_CONFIG", None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_init(self, d=None, **kw):
        a = SimpleNamespace(dir=os.path.join(self.tmp, "deploy"), yes=True, tz=None, lang=None)
        a.__dict__.update(kw)
        out = io.StringIO()
        rc = I.run(a, det=d or det(), out=out)
        return rc, out.getvalue()

    def test_writes_a_deploy_dir_that_loads_and_a_plan_that_passes_preflight(self):
        rc, out = self.run_init()
        self.assertEqual(rc, 0, out)
        dep = os.path.join(self.tmp, "deploy")
        for f in ("boobook.json", "hosts.tsv", "expect.tsv", "plans/hello.json", "plans/hello_step.py", "README.txt"):
            self.assertTrue(os.path.exists(os.path.join(dep, f)), f)
        cfg = C.load(os.path.join(dep, "boobook.json"))
        self.assertEqual(cfg["display_tz"], "America/Chicago")
        self.assertEqual(cfg["default_owner"], "sam")
        self.assertEqual(cfg["watchdog"]["empty_mem_mb"], "auto")
        self.assertEqual(cfg["watchdog"]["idle_util"], 25)          # WSL card with memory in use = a desktop
        self.assertTrue(os.path.exists(cfg["patrol"]["hosts_file"]))
        with open(cfg["patrol"]["hosts_file"]) as f:
            self.assertIn("local\tyes", f.read())
        with open(os.path.join(dep, "plans", "hello.json")) as f:
            plan = json.load(f)
        self.assertIsNone(W.steps_preflight(plan, cfg, check_done_dir=True))
        self.assertEqual(plan["gpus"], [0])
        self.assertIn("$BOOBOOK_DONE", plan["steps"][0]["cmd"])
        # found from anywhere through ~/.config/boobook/config.json
        self.assertEqual(os.path.realpath(C.find_config()), os.path.realpath(os.path.join(dep, "boobook.json")))
        self.assertIn("boobook up local", out)

    def test_optional_features_listed_and_all_off(self):
        rc, out = self.run_init()
        cfg = C.load(os.path.join(self.tmp, "deploy", "boobook.json"))
        for f in I.OPTIONAL_FEATURES:
            self.assertIn(f["key"], out)
            if f["switch"]:
                sec, key = f["switch"]
                self.assertEqual(cfg[sec][key], C.DEFAULTS[sec][key])
                self.assertNotEqual(cfg[sec][key], f["on"])

    def test_never_overwrites(self):
        self.run_init()
        p = os.path.join(self.tmp, "deploy", "boobook.json")
        with open(p, "w") as f:
            f.write('{"lang": "zh"}')
        rc, out = self.run_init()
        with open(p) as f:
            self.assertEqual(f.read(), '{"lang": "zh"}')
        self.assertIn("kept", out)

    def test_no_gpu_writes_a_cpu_demo(self):
        rc, out = self.run_init(d=det(gpus=[], smi=False))
        with open(os.path.join(self.tmp, "deploy", "plans", "hello.json")) as f:
            plan = json.load(f)
        self.assertEqual(plan["gpus"], [])
        self.assertTrue(all(s["gpu_check"] is False for s in plan["steps"]))
        cfg = C.load(os.path.join(self.tmp, "deploy", "boobook.json"))
        self.assertEqual(cfg["gpu"]["backend"], "none")

    def test_doctor_names_hidden_processes_and_display(self):
        cfg = C.load(None)
        lines, blocked = D.report(cfg, det(), None)
        txt = "\n".join(lines)
        self.assertIn("WSL / container", txt)
        self.assertIn("idle_util = 25", txt)
        self.assertFalse(blocked)
        lines, blocked = D.report(cfg, dict(det(), python=(3, 8, 10)), None)
        self.assertTrue(blocked)

    def test_cli_dispatch(self):
        with redirect_stdout(io.StringIO()) as so:
            self.assertEqual(cli.main(["--help"]), 0)
        self.assertIn("doctor", so.getvalue())
        self.assertEqual(cli.main(["nope"]), 2)


class Messages(unittest.TestCase):
    def test_same_keys_and_english_has_no_chinese(self):
        self.assertEqual(set(i18n.EN), set(i18n.ZH))
        cjk = re.compile(r"[一-鿿]")
        bad = [k for k, v in i18n.EN.items() if cjk.search(v)]
        self.assertEqual(bad, [])

    def test_up_has_no_hard_coded_chinese(self):
        src = open(os.path.join(helpers.ROOT, "boobook_watch", "up.py"), encoding="utf-8").read()
        self.assertIsNone(re.search(r"[一-鿿]", src))


if __name__ == "__main__":
    unittest.main()
