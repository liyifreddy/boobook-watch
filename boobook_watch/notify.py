"""Pluggable alert outputs ("sinks"). All are OFF by default.

The watchdog always writes events.log (the built-in file output); that never depends on a network.
Extra sinks are listed in config "notify": {"sinks": [...]} and only receive alerts that already
passed the watchdog's de-duplication and hourly cap, and only for the levels they ask for
(default: only ⛔). A failing sink never stops the watchdog; the failure is written to events.log.

  file     append each alert as one JSON line to another file (shared mount, log shipper)   docs/notify/file.md
  email    SMTP via smtplib                                                                  docs/notify/email.md
  wandb    wandb.alert (needs the wandb package and network access to wandb;                 docs/notify/wandb.md
           unreachable from some regions, e.g. from mainland China it was refused with HTTP 403)
  webhook  HTTP POST of a JSON body (Slack / Feishu / ntfy / n8n style endpoints)            docs/notify/webhook.md

Why the default is "push nothing": see docs/design.md, section "Alerts".
"""
from __future__ import annotations

import json
import os


def cut_bytes(s, n):
    """Cut a string to at most n UTF-8 bytes without breaking a character (some services silently drop long titles)."""
    b = s.encode("utf-8")
    if len(b) <= n:
        return s
    return b[:n].decode("utf-8", "ignore")


class Sink:
    type = "base"

    def __init__(self, spec):
        self.spec = spec
        self.levels = spec.get("levels", ["⛔"])
        self.name = spec.get("name") or self.type

    def wants(self, ev):
        return ev.get("level") in self.levels

    def title(self, ev):
        return cut_bytes("%s · %s · %s · %s" % (ev.get("level"), ev.get("box"), ev.get("chain"), ev.get("kind")),
                         int(self.spec.get("title_max_bytes", 64)))

    def send(self, ev):
        raise NotImplementedError


class FileSink(Sink):
    type = "file"

    def send(self, ev):
        path = os.path.expanduser(self.spec["path"])
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")


class EmailSink(Sink):
    type = "email"
    smtp_factory = None   # tests replace this

    def send(self, ev):
        import smtplib
        from email.message import EmailMessage
        s = self.spec
        msg = EmailMessage()
        msg["Subject"] = self.title(ev)
        msg["From"] = s["from"]
        msg["To"] = ", ".join(s["to"] if isinstance(s["to"], list) else [s["to"]])
        msg.set_content(ev.get("text", "") + "\n\n" + json.dumps(ev, ensure_ascii=False, indent=1))
        factory = self.smtp_factory or (smtplib.SMTP_SSL if s.get("ssl") else smtplib.SMTP)
        with factory(s["host"], int(s.get("port", 587)), timeout=int(s.get("timeout_s", 20))) as c:
            if s.get("starttls", True) and not s.get("ssl"):
                c.starttls()
            if s.get("user"):
                c.login(s["user"], os.environ.get(s.get("password_env", "BOOBOOK_SMTP_PASSWORD"), ""))
            c.send_message(msg)


class WandbSink(Sink):
    type = "wandb"
    _run = None

    def send(self, ev):
        import wandb  # optional dependency; ImportError is reported as a sink failure
        if WandbSink._run is None:
            WandbSink._run = wandb.init(project=self.spec.get("project", "boobook-watch"), job_type="alerts",
                                        entity=self.spec.get("entity"), reinit=True)
        lvl = {"⛔": wandb.AlertLevel.ERROR, "⚠️": wandb.AlertLevel.WARN}.get(ev.get("level"), wandb.AlertLevel.INFO)
        wandb.alert(title=self.title(ev), text=ev.get("text", ""), level=lvl)


class WebhookSink(Sink):
    type = "webhook"

    def send(self, ev):
        import urllib.request
        s = self.spec
        url = s.get("url") or os.environ.get(s.get("url_env", "BOOBOOK_WEBHOOK_URL"), "")
        if not url:
            raise ValueError("no url (set 'url' or the env var named by 'url_env')")
        body = {s.get("text_field", "text"): self.title(ev) + "\n" + ev.get("text", "")}
        if s.get("include_event", True):
            body["event"] = ev
        req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                     headers=dict({"Content-Type": "application/json"}, **s.get("headers", {})))
        with urllib.request.urlopen(req, timeout=int(s.get("timeout_s", 10))) as r:
            if r.status >= 300:
                raise RuntimeError("HTTP %d" % r.status)


TYPES = {c.type: c for c in (FileSink, EmailSink, WandbSink, WebhookSink)}


def make_sinks(cfg):
    out = []
    for spec in ((cfg or {}).get("notify") or {}).get("sinks") or []:
        if spec.get("enabled", True) is False:
            continue
        cls = TYPES.get(spec.get("type"))
        if not cls:
            raise SystemExit("unknown notify sink type %r (known: %s)" % (spec.get("type"), ", ".join(TYPES)))
        out.append(cls(spec))
    return out


def dispatch(sinks, ev):
    """Send one event to every sink that wants it. -> [(sink_name, error_repr)] for failures."""
    errs = []
    for s in sinks:
        if not s.wants(ev):
            continue
        try:
            s.send(ev)
        except Exception as e:  # a sink must never take the watchdog down
            errs.append((s.name, repr(e)[:200]))
    return errs
