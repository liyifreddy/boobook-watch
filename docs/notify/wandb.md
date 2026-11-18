# Sink: wandb

```json
{"type": "wandb", "project": "boobook-watch", "entity": null, "levels": ["⛔"], "title_max_bytes": 64}
```
Calls `wandb.alert` (optional dependency; the watchdog itself stays standard-library only). Needs the `wandb`
package, an API key in the usual wandb environment, and network access to the wandb service.

**Not reachable from everywhere:** requests from machines in mainland China were refused (HTTP 403) when this
was last tried, while the same request from Europe worked. Titles longer than 64 bytes were silently dropped by
the service, hence the byte cut. Prefer the file output plus a patrol there.
