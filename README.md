# boobook-watch

> Status: **0.1.0 release candidate.** Not yet on PyPI or a public repository. Interfaces may still change.
> 中文说明：[README.zh-CN.md](README.zh-CN.md)

Keep unattended GPU job chains moving overnight, and make sure someone knows when they stop.

boobook-watch is for small teams that rent GPU machines and run multi-step jobs (generate → train →
evaluate) while nobody is watching. Its one goal: **a machine must never sit idle and billed without anyone
knowing.** It is pure Python standard library on the GPU machine (copy a directory, no `pip install`), it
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
- **Contention records** – who else was on the GPU and CPU at each step start and end, in a snapshot you can
  keep next to the experiment.

## Deployment shapes

| Shape | Entry point | Where it runs |
|---|---|---|
| First config | `bin/boobook-init [boobook.json]` | your computer (fills `display_tz` from it) |
| Watchdog | `bin/boobook-box [--config C] start PLAN.json` | GPU machine (Linux) |
| Start + register in one go | `bin/boobook-up HOST PLAN.json` | your computer |
| Patrol | `bin/boobook-patrol` | your computer (Linux / WSL / macOS) |
| Relay patrol | `bin/boobook-relay round` (cron) | an always-on small machine |
| Board | `patrol_out/board.md`, `bin/boobook-board FILE [--timeline]` | anywhere |
| Snapshot | `bin/boobook-snapshot --out RUN/machine.json` | GPU machine |
| Card intake | `bin/boobook-intake` | your computer → GPU machine |
| Wait for a chain's end | `scripts/chain_done.sh WATCH_HOME CHAIN` | GPU machine |

**Keep your deployment apart from this code.** Your `boobook.json`, the expect file (what should be running),
the hosts list and the patrol output hold real machine names: put them in a directory of your own and point
`--config` at it. `examples/` holds the same files with made-up names; the privacy test
(`tests/test_privacy_scan.py`) scans this tree and must stay green.

## Quick start

```bash
bin/boobook-init ~/boobook-deploy/boobook.json     # writes it from examples/boobook.example.json with this computer's
                                                   # time zone (never overwrites); then edit watch_home, disks, hosts file, lang
bin/boobook-up --config ~/boobook-deploy/boobook.json gpu-a examples/plans/basic.json
bin/boobook-patrol --config ~/boobook-deploy/boobook.json; echo "exit $?"
cat patrol_out/board.md
# on the machine, after handling an alert:
bin/boobook-box ack --chain basic_two_steps --by alice --note "re-ran s2"
```
Host aliases come from your own ssh config; the tool stores no addresses, ports or keys.

## Try it on one computer

No second machine and no ssh: one Linux (or WSL2) computer with an NVIDIA GPU, and a `python3` with PyTorch +
CUDA for the demo load `examples/local/gpu_load.py` (boobook-watch itself needs only the standard library).

```bash
mkdir -p ~/boobook-try/out && cp examples/local/* ~/boobook-try/
printf 'localhost\tyes\tthis computer\n' > ~/boobook-try/hosts.tsv
C=~/boobook-try/boobook.local.json
bin/boobook-box --config $C start ~/boobook-try/two_steps_gpu.json   # returns once the watchdog has registered
bin/boobook-box --config $C show --chain try_two_steps
bin/boobook-patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
until scripts/chain_done.sh ~/boobook-try/watch try_two_steps; do sleep 10; done
bin/boobook-box --config $C start ~/boobook-try/idle_and_leftover.json
until scripts/chain_done.sh ~/boobook-try/watch try_idle_and_leftover; do sleep 10; done
bin/boobook-patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
```
What you should see, in `~/boobook-try/watch/<chain>/events.log` and on the board:
- `try_two_steps`: s1 holds 2 GB for 90 s (`status.json` shows the card's utilisation and memory), s2 follows,
  `ALL_DONE`, and a ⚠️ "chain finished; GPU is empty now".
- `try_idle_and_leftover`: s1 leaves a child behind that ignores SIGTERM → ⛔ `step_residue` "… SIGKILL for 1",
  s2 still starts; s2 holds the GPU but computes nothing → after 2 min ⚠️ idle stop, the fallback runs, `ALL_DONE`
  with "fallback used".

Notes. `patrol.ssh` in `boobook.local.json` is `sh -c 'shift; exec "$@"'`: it drops the host name and runs the
probe on this computer, so this exercises the probe, the judgement and the board but not ssh. `display_tz` is
left empty: this computer's zone is used and the watchdog says so once. A GPU that also drives a desktop holds
1–2 GB and shows short utilisation spikes, so this config raises `empty_mem_mb` to 2500 and `idle_util` to 25;
on headless rented machines keep the defaults. Under WSL `nvidia-smi` cannot list GPU processes: snapshots show
no GPU processes and the noise floor cannot see other people's processes (see CHANGELOG, known issues).
Checked with 0.1.0 on WSL2 with one RTX 4060 Laptop GPU (8 GB).

## Configuration

One JSON file (`docs/config.md`); plan format in `docs/plan-schema.md`. Messages in English or Chinese (`lang`).
Noise floor and free-card table: `docs/noise.md`.
Optional, off by default: deadlines, marker-driven release, outside jobs resumed once, extra patrol checks (`docs/config.md`, "Optional: deadlines, release, outside jobs, patrol checks").

**Time:** you choose one IANA zone (`display_tz`; `boobook-init` fills in your computer's). Every machine shows
and reads times in it: `boobook-up` copies it to the machine, times without an offset (`plan_end: "08:30"`) are
read in it and stored once as an absolute time, files store epoch seconds or ISO 8601 with offset, and a machine
whose clock runs in another zone says so once in its events.

## Alerts

Default: files only (`events.log`, `status.json`, the board). Optional sinks, all off by default and fed only
after de-duplication: file, e-mail, wandb, webhook (`docs/notify/`). Why we default to not pushing:
`docs/design.md`, "Alerts".

## Operating it: what the long run taught

How a chain is hung, handed over and watched: `docs/how-it-works.md`. Operating rules: `docs/operating.md`. `boobook-done` and the optional agent steward: `docs/operating.md`, `docs/steward.md`.

The tool watches chains. A fleet also needs a few habits around it:

1. **Watch the sessions, not only the chains.** Agents or people that start work on a machine should leave
   marker files there (`<name>_DONE`, `STOP_<name>`) and a hard-stop guard (stop new episodes at time X, kill at
   time Y, write a deadline log). Whoever decides about the machine reads those markers, not the process table.
2. **Let markers, not memory, drive shutdown.** A small loop on the machine releases it only when it sees
   `RELEASE_READY`, and that marker is written only after the backup has been verified and no new file appeared
   after it. "It can be shut down" said in chat does not count.
3. **Read every card on a schedule.** Besides the patrol, a periodic per-card readout (GPUs above 5 % utilisation,
   free disk, number of sessions / processes) turned into a list of idle cards is what keeps a fleet busy: idle
   cards get work at once.
4. **Stop the watchers before the machine.** Do not put checks or re-checks on a machine about to be released,
   and when you pause something (an upload, an API), pause the timers and marker-waiting scripts that would do it
   too.
5. **Clean your own background loops at the end of the day.** A one-off `until ssh host test -e FLAG; do sleep 30; done`
   keeps polling long after the machine is gone. List and stop every background loop on your computer that still
   points at released machines.

**Boundary you cannot fix on the machine:** if the provider stops the machine (billing, maintenance), the
watchdog on it dies with it and can report nothing. Only the patrol from your computer or the relay notices
("cannot connect"). Keep one of them running; do not rely on machines watching each other.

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

To be decided before the first public release.
