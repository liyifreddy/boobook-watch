# Sink: webhook

```json
{"type": "webhook", "url_env": "BOOBOOK_WEBHOOK_URL", "headers": {}, "text_field": "text",
 "include_event": true, "levels": ["⛔"], "timeout_s": 10}
```
One HTTP POST per alert with `{"text": "<title>\n<sentence>", "event": {...}}` (standard library `urllib`).
`text_field` adapts to services that expect another key; `url` may be given directly, but `url_env` keeps
secret URLs out of files. Works with chat incoming webhooks, ntfy, n8n and similar. Failures are written to
`events.log` as `notify_fail`; the alert itself is never lost.
