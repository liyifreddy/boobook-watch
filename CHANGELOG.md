# Changelog

## 0.1.2 (2026-12-09)

### Fixed
- `boobook up` and `boobook doctor --host` check every file of a directory in `up.files`, not only the directory:
  a file deleted inside a deployed directory is reported and sent again.
- `boobook intake plan HOST` without the intake section configured prints one line (which key is missing, where to
  set it) and exits 2 instead of a traceback.
- `config.py`: two comments in the `up` defaults were on the wrong line.

### Documentation
- README (en / de / zh-CN): the Limits and "what the local tests do not cover" lines now say what was tried on real
  machines and what was not.

## 0.1.1 (2026-12-09)

Documentation only: README install and status lines.

## 0.1.0 (2026-12-09)

First release, merged from the two copies that were in use: the field-tested watchdog / patrol and the copy
that added card intake and the noise floor.

### Added
- **After the first weeks in use.** `boobook up` sends the package, `up.files` (e.g. the intake protocol
  scripts), the plan and its config as one packed stream over one ssh, skips code the machine already has (by
  hash) and sends a missing deployed path again on the spot; one line gives size and time. `boobook doctor --host H`
  checks the deploy on a machine. `boobook intake plan` writes to `<config dir>/plans/` whatever the current
  directory. Ended chains (ALL_DONE / CHAIN_FAIL / STOPPED, or a `[done]` / `[failed]` / `[stopped]` / `[refused]`
  note) are never reported as should-be-running; `patrol.mark_ended` (off by default) writes those markers into the
  expect file; `boobook expect prune [--dry-run] [--yes]` removes finished rows after a backup.
- **After the remote trial.** Free-card table: a GPU process whose PID this machine cannot see shows as
  "unidentified", and counts as our step when one of our chains watches the card. Events name the machine by the
  alias given to `boobook up` and also carry its `hostname`. `box stop` marks the chain stopped by hand (expect note
  `[stopped]`, or the machine's STOP / STOPPED flag), so the patrol no longer reports it as should-be-running.
  `intake show` prints only JSON on stdout (`--json`: no summary line at all). `boobook up` gives up on a hung ssh
  after `up.ssh_timeout_s` (180) and says why.
- **Steward hardening.** Action values may not start with `-` or contain `..`; absolute paths only under
  `watch_home` or the deploy directory; `steward.action_max_per_round` (default 2). The agent gets
  `board_steward.md` / `last_steward.json`, where other processes' command lines are removed.
- **Defaults.** `boobook init` writes English unless `--lang zh`; `boobook up local` chains name their machine
  `local` like the patrol does; an empty `first_episode_require` is refused; the card check can be turned on
  from `boobook init`.
- **Leftover sweep.** Every step's processes carry `BOOBOOK_CHAIN` / `BOOBOOK_STEP`; after each attempt, after a
  stop and at the chain's end, processes still carrying the tag are terminated (SIGTERM, then SIGKILL) and
  reported (`step_residue`); if any survive SIGKILL no new step starts (`residue_stuck`).
- **Chain-tagged GPU processes on the board.** The probe names the chain of every tagged GPU process; the board
  shows ⛔ for a finished chain whose processes still run, for tagged processes without a chain directory, and
  for a GPU process of one of `own_users` that no chain watches.
- **Plans need an owner.** `boobook-up` refuses a plan without `owner`.
- **Start preflight.** Every step needs `name`, `cmd` and an absolute `done` path (`~/` is expanded on the
  machine); on the machine the done flag's directory must be writable. Refused plans still get an expect row
  ("start refused: <reason>"), corrected in place when the chain later starts. This includes intake plans and
  plans the card refuses at intake admission.
- **Restart keeps the previous end.** `ALL_DONE` / `CHAIN_FAIL` / `STOPPED` are renamed `*.keep_<stamp>`;
  `status.json` carries `last_end_state` / `last_end_at` / `last_end_marker`.
- **First episode first.** A gated step runs its first episode alone and goes on only when the readout file
  passes the configured rules (`watchdog.first_episode_require`, default `ok == true`).
- **Per-card GPU judgement.** "Is this card free / is someone else on it" is judged per GPU, not per machine.
- **Card intake** (`boobook-intake`, `intake.*`, off by default) and **compute noise floor** (`noise.*`, off by
  default). Design reviewed; code not yet independently reviewed.
- `scripts/chain_done.sh`: exit 0 once any terminal flag exists.
- `examples/local/`: a config and two plans to try the watchdog, the sweep, the idle stop and the patrol on one
  computer with one GPU, no ssh (README, "Try it on one computer").

### Fixed
- Stopping a step whose group leader was already gone returned at once and left its children running; the sweep
  now runs in every case, and a normally finished step no longer overlaps with leftovers of the previous one.
- `STOP` was treated as a terminal state by waiting scripts, so a backup could start before the step had been
  killed; only `ALL_DONE`, `CHAIN_FAIL` and `STOPPED` count.
- Waiting with `ls ALL_DONE CHAIN_FAIL STOPPED` waited for ever when one flag was missing (`chain_done.sh`).
- A step-level gate could not stop later episodes inside the same step, and a machine-wide GPU check missed a
  second card on the same machine (first-episode split; per-card judgement).
- A relative `done` path, or a done directory that is not writable, was found only after the chain had started.
- Exit code 137 / -9 (out of memory / killed from outside; -9 when the step's own leader is killed) and an adopted
  process that ended without a done flag were not treated as crashes and were never re-run.

### Noise floor by memory reconciliation, free-card table
- Noise floor reconciles each card's used memory with the listed processes (`noise.card_floor_mb`,
  `noise.foreign_mem_mb`): unlisted memory next to our listed step is foreign; our step on a card that lists nothing
  (WSL, containers) is "unseen", never clean. Episodes overlapping gaps or unseen intervals go to `unobserved`.
  Tagged (`BOOBOOK_CHAIN`) processes count as ours; pmon "off" no longer keeps baselines limited; slow is judged per
  step. Free-card table on the board (`board.gpu_table`, off by default). See `docs/noise.md`.

### Known issues
- `boobook-intake show` prints the credential as written at the end of the intake ("ok" = the fingerprint did not
  change during the intake); it does not re-check the environment now, `boobook-intake check PLAN` does.
- The board's "more than one chain running" ⚠️ also counts a chain whose watchdog is gone.
- The board's expect row of a running chain is rewritten to "start refused" when the same chain is started again
  with a bad plan.
- The watchdog cannot report anything when the provider stops the machine; rely on the patrol or the relay.
