# Outside long jobs: resume once (`boobook-external`, off by default)

A job that was started by hand (not as a chain step) is invisible to the watchdog. `boobook-external` watches one
such job and, if it dies without its done flag, starts it again **once**, with the same command and directory.

```json
{"name": "collect_s3", "cmd": "bash /data/jobs/collect.sh s3 --resume", "cwd": "/data/jobs",
 "done": "/data/out/s3.DONE", "match": "collect.sh s3", "log": "/data/out/s3.resume.log"}
```
`boobook-external --config boobook.json spec.json` (config `external.enabled: true`).

* Alive = a process whose command line contains `match` (default: `cmd`), or one carrying `BOOBOOK_EXTERNAL=<name>`
  (the resumed run gets it). Missing on two looks in a row = dead.
* Dead and no done flag: resumed (⚠️). Dead again after `retries` resumes: ⛔, not started again, exit 1.
  Done flag present: exit 0. It never kills anything.
* The command must be safe to run twice (resume, not start over). Events and status: `<state_dir>/<name>/`;
  ⛔ and ⚠️ also go to your `notify.sinks` if their levels ask for them.
