# boobook-watch

[![test](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml/badge.svg)](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml)

> Status: **0.1.0 release candidate.** Not yet on PyPI or a public repository. Interfaces may still change.
> 中文说明：[README.zh-CN.md](README.zh-CN.md)

Keep unattended GPU job chains moving overnight, and make sure someone knows when they stop.

boobook-watch is for small teams that rent GPU machines and run multi-step jobs (generate → train →
evaluate) while nobody is watching. Its one goal: **a machine must never sit idle and billed without anyone
knowing.** It is pure Python standard library (`pip install` adds nothing else; on a GPU machine `boobook up` copies the package), it
pushes nothing by default, and it never needs a service to be reachable.

It grew out of a multi-week project in which dozens of rented GPU machines ran evaluation and
data-generation chains around the clock; the rules below about leftover processes, restarts, refused plans and
"how to operate it" are what that run taught.

## What it does

- **On the GPU machine** – one watchdog per chain runs a plan step by step. A step counts as done only if it
  ended by itself and wrote its *done flag* (exit code 0 alone is not enough; log words and claim files are never
  read). Before every new launch – first try, crash re-run or fallback – it checks STOP, the disks and the
  step's GPUs, card by card; a GPU it cannot read is never treated as empty. Two explicit exceptions, both
  written as alerts: a GPU still busy after `empty_wait_min` is used anyway (⚠️), and
  `gpu_unknown_policy: start_after` starts after a wait (⛔). It re-runs crashed steps a limited number of times
  (139 / 134 / SIGSEGV / SIGABRT / 137), switches to a fixed fallback when a step fails, stops steps that idle on
  the GPU, pauses when a disk runs low, and writes every incident as one readable sentence
  (where · what happened · what it did · what you must do · which file).
- **Leftover processes are swept** – every process a step starts carries `BOOBOOK_CHAIN` / `BOOBOOK_STEP` in its
  environment. After each attempt, after a stop and at the chain's end, whatever still carries the tag is
  terminated (SIGTERM, then SIGKILL) and reported; if something survives SIGKILL, no new step starts.
- **Plans are checked before anything starts** – no owner, a step without name / cmd / done, a relative done
  path, a done directory that is not writable: refused with the reason, and the refusal is still visible on the
  board.
- **Restarts keep the evidence** – the previous run's terminal flags are renamed `*.keep_<stamp>`, never deleted.
- **First episode first** – optionally, the first episode of a step runs alone; the rest starts only when its
  readout file says what you configured it must say (`watchdog.first_episode_require`).
- **From your computer** – a read-only patrol visits every machine over ssh, compares with what *should* be
  running, and writes a one-page board: ⛔ act now / ⚠️ look / ✅ fine; exit code 0 / 1 / 2.
- **From an always-on relay** – the same patrol by cron every 30 minutes, with a key restricted to the
  read-only probe, so there is a timestamped record while your computer is off.
- **Card intake and noise floor** (off by default) – `boobook-intake` runs one fixed protocol on a card from a
  fresh directory and publishes a credential only if it passes with an unchanged fingerprint; with
  `intake.require_intake` no other chain starts without it. `noise.enabled` records per-episode times, who else is
  on the card, a baseline with a quality label, and yellow "may be disturbed" intervals next to the run.
  `intake.enabled` adds a hardware check per GPU and bad-GPU marking (`docs/plan-schema.md`, "Card check").
- **Contention records** – who else was on the GPU and CPU at each step start and end, in a snapshot you can
  keep next to the experiment.

## Deployment shapes

| Shape | Entry point | Where it runs |
|---|---|---|
| First config | `boobook init [DIR]` (wizard), `boobook doctor` | your computer (fills `display_tz` from it) |
| Watchdog | `boobook box [--config C] start PLAN.json` | GPU machine (Linux) |
| Start + register in one go | `boobook up HOST PLAN.json` (`HOST` = `local` for this computer) | your computer |
| Patrol | `boobook patrol` | your computer (Linux / WSL / macOS) |
| Relay patrol | `boobook relay round` (cron) | an always-on small machine |
| Board | `patrol_out/board.md`, `boobook board FILE [--timeline]` | anywhere |
| Snapshot | `boobook snapshot --out RUN/machine.json` | GPU machine |
| Card intake | `boobook intake` | your computer → GPU machine |
| Wait for a chain's end | `scripts/chain_done.sh WATCH_HOME CHAIN` | GPU machine |

**Keep your deployment apart from this code.** Your `boobook.json`, the expect file (what should be running),
the hosts list and the patrol output hold real machine names: put them in a directory of your own and point
`--config` at it. `examples/` holds the same files with made-up names; the privacy test
(`tests/test_privacy_scan.py`) scans this tree and must stay green.

## Five-minute start (one Linux GPU machine, no ssh)

```bash
pip install .                             # in this directory; Python ≥ 3.9, nothing else is installed
                                          # (once on PyPI: pip install boobook-watch)
boobook init                              # detects GPU, disks and time zone, asks ≤ 4 questions,
                                          # writes ~/boobook-deploy/ with a config and a two-step demo plan
boobook up local ~/boobook-deploy/plans/hello.json   # starts the watchdog and registers the chain as expected
boobook patrol                            # reads the machine and writes the board; exit 0 / 1 / 2
cat ~/boobook-deploy/patrol_out/board.md  # the chain while it runs, then ALL_DONE after about two minutes
```

What you just saw: the watchdog ran step 1, waited for its *done flag*, checked the GPU was empty, ran step 2,
and wrote `ALL_DONE`. Now break it on purpose — `boobook box stop --chain hello`, or delete a done flag and
start again — and run the patrol: the board says what happened and what you must do.
`boobook doctor` says what works on this computer (WSL and containers cannot list GPU processes).

**Your own jobs:** copy `plans/hello.json`, put your commands in `cmd`, and end each one with
`&& touch "$BOOBOOK_DONE"` (exit code 0 alone does not count as done).
**More machines:** add their ssh aliases (the `Host` names of your own `~/.ssh/config`; the tool stores no
addresses, ports or keys) to `~/boobook-deploy/hosts.tsv` and use `boobook up <alias> PLAN`.
**Your computer sleeps at night:** see `docs/relay.md` (advanced).
Every command is `boobook <command>`; the older `boobook-<command>` names still work.

## Try the failure cases on one computer

A leftover process, an idle step, a fallback: `docs/try-local.md`.

## Configuration

One JSON file (`docs/config.md`); plan format in `docs/plan-schema.md`. Messages in English or Chinese (`lang`).
Noise floor and free-card table: `docs/noise.md`.
Optional, off by default: deadlines, marker-driven release, outside jobs resumed once, extra patrol checks (`docs/config.md`, "Optional: deadlines, release, outside jobs, patrol checks").

**Time:** you choose one IANA zone (`display_tz`; `boobook init` fills in your computer's). Every machine shows
and reads times in it: `boobook-up` copies it to the machine, times without an offset (`plan_end: "08:30"`) are
read in it and stored once as an absolute time, files store epoch seconds or ISO 8601 with offset, and a machine
whose clock runs in another zone says so once in its events.

## Alerts

Default: files only (`events.log`, `status.json`, the board). Optional sinks, all off by default and fed only
after de-duplication: file, e-mail, wandb, webhook (`docs/notify/`). Why we default to not pushing:
`docs/design.md`, "Alerts".

## Operating it

How a chain is hung, handed over and watched: `docs/how-it-works.md`. Operating rules: `docs/operating.md`. `boobook-done` and the optional agent steward: `docs/operating.md`, `docs/steward.md`.

Five habits the long run taught, and the one boundary no tool on the machine can fix: `docs/operating.md`.

## Tests

```bash
python3 -m unittest discover -s tests -t tests
bash tests/selftest_1111/run_all.sh   # restart / preflight / crash-retry self-tests (messages in Chinese)
python3 tools/privacy_scan.py         # must report 0 findings before anything is published
```
Tests run offline on one Linux computer, need no GPU and use the example config; ssh / scp are replaced by
fakes. They pin the design constraints: the probe is read-only, the relay trusts terminal state only, the relay
key refuses everything but the probe, leftover processes are swept, and the tree contains no private data.

**What the local tests do not cover:** a real chain on a rented GPU machine (real `nvidia-smi`, real ssh /
scp, container PID namespaces, provider shutdowns) and a relay patrol over the network. The sweep, the
preflight and the restart rules have been checked on fake `/proc` trees and one short two-step chain on one
rented machine; before you trust the release on a fleet, run one full chain on one rented machine and one
relay round against it.

## Limits

- Watchdog: Linux only (`fcntl`, `/proc`, `setsid`). Patrol: any POSIX system with ssh.
- GPU readout: NVIDIA (`nvidia-smi`) or none; other vendors need a backend.
- Inside containers GPU PIDs may belong to the host namespace; such memory is shown as "unidentified" and is not
  counted as contention while one of your chains watches that card. GPU memory is judged per card.
- It cannot shut a machine down unless you give it a command (`on_chain_end`).
- The intake and noise-floor modules are new in this release and have not had an independent code review yet.

## License

MIT, see [LICENSE](LICENSE).
