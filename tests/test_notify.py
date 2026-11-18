"""Alert sinks: off by default, each one testable without a real service."""
import json
import os
import shutil
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from helpers import make_cfg, tmpdir

from boobook_watch import notify as N

EV = {"level": "⛔", "kind": "rc_nonzero", "box": "gpu-a", "chain": "nightly_evaluation_with_a_long_name",
      "text": "gpu-a · chain nightly · step s1: failed", "step": "s1"}


class Sinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_pushes_nothing(self):
        cfg, _ = make_cfg(self.tmp)
        self.assertEqual(N.make_sinks(cfg), [])   # every sink in the example config is disabled

    def test_levels_filter(self):
        s = N.FileSink({"type": "file", "path": os.path.join(self.tmp, "a.jsonl")})
        self.assertTrue(s.wants(EV))
        self.assertFalse(s.wants(dict(EV, level="⚠️")))

    def test_file(self):
        p = os.path.join(self.tmp, "x", "alerts.jsonl")
        self.assertEqual(N.dispatch([N.FileSink({"type": "file", "path": p})], EV), [])
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.loads(f.readline())["kind"], "rc_nonzero")

    def test_title_is_cut_by_bytes(self):
        s = N.Sink({"type": "x"})
        title = s.title(dict(EV, chain="链" * 40))
        self.assertLessEqual(len(title.encode("utf-8")), 64)

    def test_webhook(self):
        got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        th = threading.Thread(target=srv.handle_request)
        th.start()
        url = "http://127.0.0.1:%d/hook" % srv.server_port
        errs = N.dispatch([N.WebhookSink({"type": "webhook", "url": url})], EV)
        th.join(5)
        srv.server_close()
        self.assertEqual(errs, [])
        self.assertEqual(got[0]["event"]["kind"], "rc_nonzero")
        self.assertIn("failed", got[0]["text"])

    def test_webhook_failure_is_returned_not_raised(self):
        errs = N.dispatch([N.WebhookSink({"type": "webhook", "url_env": "BOOBOOK_TEST_NO_SUCH_VAR"})], EV)
        self.assertEqual(len(errs), 1)

    def test_email(self):
        sent = []

        class FakeSMTP:
            def __init__(self, host, port, timeout):
                self.calls = [("connect", host, port)]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def starttls(self):
                self.calls.append("tls")

            def login(self, u, p):
                self.calls.append(("login", u))

            def send_message(self, m):
                sent.append((m, self.calls))

        s = N.EmailSink({"type": "email", "host": "smtp.example.org", "port": 587, "user": "u@example.org",
                         "from": "u@example.org", "to": ["v@example.org"]})
        s.smtp_factory = FakeSMTP
        self.assertEqual(N.dispatch([s], EV), [])
        msg, calls = sent[0]
        self.assertIn("tls", calls)
        self.assertLessEqual(len(msg["Subject"].encode("utf-8")), 64)

    def test_wandb_without_package_is_a_reported_failure(self):
        try:
            import wandb  # noqa: F401
            self.skipTest("wandb installed; not contacting the service from tests")
        except ImportError:
            pass
        errs = N.dispatch([N.WandbSink({"type": "wandb"})], EV)
        self.assertEqual(len(errs), 1)
        self.assertIn("wandb", errs[0][1])

    def test_unknown_sink_type_is_rejected(self):
        with self.assertRaises(SystemExit):
            N.make_sinks({"notify": {"sinks": [{"type": "pager"}]}})


if __name__ == "__main__":
    unittest.main()
