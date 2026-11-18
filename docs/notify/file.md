# Sink: file

Always on, not configurable: `events.log` in every chain directory (one human line + JSON per alert).
The optional `file` sink additionally appends each alert as one JSON line to another path, e.g. a shared
mount or a file a log shipper picks up.

```json
{"type": "file", "path": "/data/boobook/alerts.jsonl", "levels": ["⛔", "⚠️"]}
```
No network. Failure (disk full, permission) is written to `events.log` as `notify_fail`.
