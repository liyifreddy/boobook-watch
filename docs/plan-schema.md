# Plan file (one JSON per chain)

```json
{
  "chain": "nightly_eval",            // directory name under watch_home; unique per machine
  "owner": "alice",                    // who the board names in "Needs: ..."
  "plan_end": "08:30",                 // promised end: ISO (with or without offset), "MM-DD HH:MM" or "HH:MM"; read in
                                       // display_tz and resolved ONCE at registration (boobook-up stores it absolute)
  "exp_id": "exp-001",                 // optional: copied into status, alerts and snapshots
  "gpus": [0],                         // GPUs this chain needs readable AND empty before each launch; [] = CPU-only
  "disks": {"/": 1500, "/data": 5000}, // disk guard thresholds in MB, re-read every tick (overrides config)
  "watch_home": "/data/boobook/watch", // optional; else config watch_home
  "config": "/data/boobook/boobook.json", // optional config path; --config on the command line wins
  "snapshot_dir": "/data/out/exp-001", // optional: copy step snapshots next to the run
  // any of these override config "watchdog" for this chain:
  "idle_min": 20, "idle_util": 5, "crash_retries": 3, "crash_rcs": [139, 134, -11, -6, 137],
  "stale_min": 30, "empty_mem_mb": 2000, "empty_wait_min": 20, "continue_on_fail": true,
  "on_chain_end": null,
  "noise_key": {"task": "pick_cube", "policy": "baseline"},   // optional: which baseline this chain's episodes compare to
  "first_episode": {"file": "/data/out/s1/first_episode_check.json", "cmd": "bash /data/jobs/collect.sh s1 1 --resume",
                    "step": "s1", "wait_min": 30},
                                       // or {"exempt": "environment setup, no episodes"}; see "First-episode readout"
  "steps": [
    {"name": "s1", "cmd": "bash /data/jobs/gen.sh", "cwd": "/data/jobs",
     "done": "/data/out/s1.DONE",        // terminal flag: the step writes it; ONLY this counts as success
     "log": "/data/out/s1.log",          // default: <chain dir>/logs/<name>.log
     "progress_regex": "episode (\\d+)/(\\d+)",
     "eta_min": 180,
     "gpu_check": true,                  // false for CPU-only steps: no GPU check before launch, no idle-stop
     "crash_retries": 3,                 // per-step override
     "needs_ok": false,                  // true: skip if the previous step failed
     "snapshot_dir": null,
     "out": "/data/out/s1",              // optional: the step's output dir; the noise sidecar goes there
     "episodes": {"file": "/data/out/s1/rows.jsonl", "id": ["episode_file"], "t_start": "t_start", "t_end": "t_end"},
                                         // optional: the producer's per-episode JSONL (noise floor timing)
     "fallback": {"cmd": "bash /data/jobs/eval_current.sh", "done": "/data/out/s1_fb.DONE", "log": "..."}}
  ]
}
```
Real files cannot contain `//` comments. A step must write its `done` file when it succeeded and must stop on
SIGTERM to its process group (SIGKILL follows after `kill_grace_s`). Steps get `BOOBOOK_CHAIN` and
`BOOBOOK_STEP` in their environment (also `WATCH_CHAIN` / `WATCH_STEP` for steps written for the first version).

### Refused before anything starts
`boobook-up` refuses a plan without `owner` (the board says whom to wake by it). `boobook-up` (on your computer)
and `start` / `run` (on the machine) refuse a plan, with a reason that names the step, when: `steps` is empty or
a step is not an object;
a step lacks `name`, `cmd` or `done`; a `done` path is not absolute (`~/...` counts as absolute and is expanded
on the machine that runs the step; a relative path would be resolved from the watchdog's cwd and never found).
On the machine, `start` / `run` also require the done flag's directory (its nearest existing parent) to be
writable. A plan refused by `boobook-up` still gets one expect row with the note `起链被拒：<reason>`
("start refused"), so the board shows why nothing runs; when that chain later starts, the row is corrected in
place. This holds for every refusal at `boobook-up`, including an intake plan that is not the one
`boobook-intake` wrote and a plan the card refuses at intake admission.

### Leftover processes
A step that daemonises or calls `setsid` leaves its process group, so stopping the group misses it. After every
attempt, after a stop and at the chain's end the watchdog finds every process that still carries this chain's
`BOOBOOK_CHAIN` / `BOOBOOK_STEP` tag, sends SIGTERM, then SIGKILL, and writes a ⛔ `step_residue`. If something
is still alive after SIGKILL, no new step starts (`residue_stuck`). The probe also tags GPU processes with their
chain; the board shows ⛔ for a finished chain whose processes still run, for tagged processes with no chain
directory, and for a GPU process of one of `own_users` that no chain watches.

### Restart
A restarted watchdog renames the previous run's `ALL_DONE` / `CHAIN_FAIL` / `STOPPED` to `<name>.keep_<stamp>`
(never deleted, never overwritten) and records `last_end_state` / `last_end_at` / `last_end_marker` in
`status.json`. Exit codes 139 / 134 / -11 / -6 and 137 / -9 (out of memory or killed from outside), and an adopted
process whose exit code was never seen, count as crashes and use the `crash_retries` budget.

### Waiting for a chain to end
Wait for ANY of the three terminal flags, never for all of them and never for `STOP` (a request, written before
the step has been killed): `boobook-done <chain> [--home <watch_home>]` exits 0 once one of `ALL_DONE`,
`CHAIN_FAIL`, `STOPPED` exists, 1 while none does, 2 if the chain directory does not exist. On a machine without
the package, `scripts/chain_done.sh <watch_home> <chain>` does the same in plain sh.

## Chain directory
`<watch_home>/<chain>/`: `status.json` · `events.log` · `logs/` · `pids/<step>.pid` (`PID start_ticks mode try`;
v1 readers use the first two fields) · `pids/<step>.members` (live processes of the step's group, `PID start_ticks` per line; lets a restarted watchdog recognise children that outlived the group leader) ·
`pids/<step>.rc` (one line per try) · `snapshots/` · `watchdog.out` · final flags `ALL_DONE` / `CHAIN_FAIL` /
`STOPPED`, and `DISK_LOW` while the disk guard holds. Old flags are renamed `.old_<time>`, never deleted.

## status.json `state` codes
`registered` · `running` · `waiting_gpu` · `waiting_disk` · `done` · `done_with_failures` · `stopped` ·
`watchdog_error`. `state_text` holds the same in the configured language. The patrol also understands the
display words written by the first version.

## First-episode readout
With `first_episode` set, the gated step (`first_episode.step`, default the first step) runs in two parts:
`first_episode.cmd` runs **only the first episode** and writes `first_episode.file`; the watchdog checks the file
and only then starts the step's own `cmd`, which collects the remaining episodes (resuming after the first). A
command that collects all episodes in one go cannot be stopped between episode 1 and episode 2 from outside, so a
plan without `first_episode.cmd` is refused. A restart with an already complete readout does not run the first
episode again; an already bad one stops the chain (the runner writes the file once per output directory).
The file the experiment runner writes after its first episode is a JSON object. What it must say is set by
`watchdog.first_episode_require`, a list of rules on dotted paths:
```json
[{"path": "ok", "op": "true"}]                                   // the default
[{"path": "rec_readback.ok", "op": "true"},                     // a stricter example: recording read back,
 {"path": "evaluator.available", "op": "true"},                 // an evaluator that could judge (its verdict
 {"path": "evaluator.result", "op": "not_null"},                // may be true or false, "could not judge" stops),
 {"path": "spec.spec_ok", "op": "true"}]                        // and the spec columns written
```
`op` is `true` (exactly true), `not_null` (there and not null) or `present` (the key is there). When a rule fails
and the object holding the value has a `reason` string, the reason is quoted in the alert. An unknown `op` or a
rule without `path` refuses the start. Checked every tick; a half-written file is read again next tick.
Not complete within `wait_min` of the step's start, an item missing, or the step ending (done flag or not)
without a complete file: the step's process group is stopped, its result is `first_episode_bad`, no later step
starts (`continue_on_fail` does not apply), `CHAIN_FAIL` is written and a ⛔ `first_episode_bad` alert naming the
missing item goes to the board. `status.json` carries `first_episode: {state: waiting | ok | bad | exempt, why}`.
With `watchdog.require_first_episode: true`, `boobook-up`, `start` and `run` refuse a plan that has neither `file`
nor an `exempt` reason, before anything is sent, registered or started.

## Intake (card admission)
`boobook-intake plan HOST [--out F]` writes (by default to `<config dir>/plans/<chain>.json`; a relative `F` is
relative to the config's directory, never to the shell's current directory) the only plan of kind `intake` for the configured protocol, with a new
`run_id` and a fresh run dir `<watch_home>/_intake/runs/<run_id>/`; start it with `boobook-up HOST F` (or, on
the card itself, `boobook-box --config C start F`). The card
accepts it only if it is exactly that plan (commands, starts, rounds, readout, run dir) and the run dir does not
exist yet. Under the card lock `<watch_home>/_host.lock` it checks that no other chain is registered and running,
then writes the credential `pending` (an earlier `pass` is gone from that moment). s1 collects, s2 reads out
(`needs_ok`, `continue_on_fail` false). The readout `{out}/readout.json`:
```json
{"run_id": "<this run_id>",
 "rounds": [{"round": 1, "episodes": [{"seed": 11, "strict": true, "rec_path": "...", "rec_ok": true}, ...]}, ...],
 "tools_version": "0.34", "report_path": "...",
 "values": {"0": {"11": 0.93, "12": 0.88}, "1": {"11": 0.93, "12": 0.88}}}
```
`run_id` must be this run's (pass `{run_id}` to `readout_cmd`), and every `rec_path` (a relative path is taken
from the run dir) must exist inside this run's dir: an old readout or old recordings never pass a new run.
`values` is optional and used only by the card check below (one number per start, per GPU).
Pass = exactly `rounds` rounds numbered 1..N, each with exactly the configured starts, every recording there,
`strict` true/false (null = could not judge), `tools_version` recorded, total exactly `rounds × starts`, passed ≥
`pass_min`; and the fingerprint after the run equal to the one before. Otherwise `fail` (judged, not good enough)
or `void` (cancelled, readout unreadable, environment changed). A restart continues the same run only while the
credential is still `pending` for it and the fingerprint is unchanged. `<run dir>/boxes_line.txt` holds the line
for your machine list. `boobook-intake show` prints the credential on the card (JSON on stdout, the machine-list
line on stderr; `show --json` prints the JSON only).

The intake plan is compared whole with the generated one: any extra key (`on_chain_end`, a step's `fallback` or
`cwd`, `crash_retries`, ...) refuses it; only `host` may differ. Starting a plan whose run has already ended is
refused and leaves the credential as it is (make a new plan to check again). While the admission runs, `start`
waits for the watchdog's verdict (state `admitting`) instead of timing out; the fingerprint is computed once, by
the watchdog under the card lock. A chain whose step process is still alive counts as running for the intake,
even if its watchdog died or was refused at a restart.

### Card check (`intake.enabled`)
The intake becomes a two-part check that publishes one credential. Part 1 `hw` (read-only, seconds, per GPU):
`nvidia-smi --query-gpu=...ecc.errors.uncorrected.volatile/aggregate.total`, `nvidia-smi -q -d ROW_REMAPPER`, and
`dmesg` lines `NVRM: Xid (PCI:...)` on that GPU's own PCI address (dmesg is the host's: Xids on other addresses
do not count). Hardware Xids 48/63/64/74/79/92/94/95/119/120 mark the GPU bad; 13/31/43/109 are only noted.
Unreadable values (ECC `N/A`, no dmesg in a container) make that GPU `unknown`, never `bad`.
Part 2 `proto`: the protocol runs on the protocol GPUs that are not bad (given to the steps as
`BOOBOOK_INTAKE_GPUS`, comma-separated), and the readout's `values` are compared per start with the card's
baseline (`_intake/proto_baseline.json`, from the first passed run's lowest good GPU) within `proto_tol`. The
credential gets `hw` (per GPU `ok` / `bad` / `unknown` with reasons), `proto` and `bad_gpus`; ordinary chains that
ask for a GPU in `bad_gpus` are refused, the other GPUs stay usable.

The fingerprint: every card's GPU UUID and driver, the instance id, interpreter path and version, `pip freeze`
(package names normalized per PEP 503, versions / URLs / paths / hashes kept as they are, sorted), each
`fingerprint_paths` entry, and the protocol. Any part unreadable = `unknown` = refused.

With `intake.require_intake`, every other chain (including `first_episode.exempt` chains) needs the `pass`
credential and an unchanged fingerprint at `boobook-up`, `start`, `run` and before every new process. A process
already running is adopted, not killed, with a ⚠️ `intake_invalid`; nothing new starts.

## Noise floor sidecar
With `noise.enabled`, every chain writes `boobook_interference.jsonl` into the step's `out` and its chain dir
(format in `boobook_watch/noise.py`): `episode` records (times only from the producer's JSONL, else `timing:
unknown`), `interval` records (`slow` or `other_proc`, open = `t_end` null, the last record per id wins) and `gap`
records (the watchdog was not looking). `noise.marks(sidecar, episode_ids)` is the reader: marked / clean /
unmatched / unknown timing, a missing sidecar is never "clean". status.json carries `noise: {open, baseline, obs}`;
the board shows open intervals as ⚠️ "may be disturbed" with the baseline quality (verified / limited / pending).

## Deadlines (optional; absent = off)
```json
{"no_new_after": "21:00", "hard_stop_at": "21:30", "rate": {"glob": "/data/out/*/RC", "window_min": 60}}
```
Read like `plan_end` (display_tz, resolved once at the first registration; a restart keeps the stored absolute
time). `no_new_after`: from then on no new step starts (first try, crash re-run, fallback); the running step goes
on. The watchdog writes `STOP_NEW` in the chain directory on time, and steps get its path as `BOOBOOK_STOP_NEW`,
so a step that runs many episodes can check it before each one and stop starting new ones. The chain then ends
`STOPPED` (or `ALL_DONE` if every step had already finished). `hard_stop_at`: the watchdog writes `STOP`, stops
the step (SIGTERM, SIGKILL after `kill_grace_s`) and every process carrying the chain's tag, and writes `STOPPED`
once none is left. Both are shown in `status.json` under `deadlines`. `rate` is only read by the patrol
(`patrol.rate`).
