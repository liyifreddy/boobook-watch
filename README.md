# 🦉 boobook-watch

<p align="center">
  <img src="docs/img/boobook-banner.jpg" width="100%"
       alt="A small Australian boobook owl watches over a row of GPU cabinets at night while robots pass job crates from one cabinet to the next">
</p>

**Keep unattended GPU job chains moving overnight, and make sure someone knows when they stop.**

🌐 **English** · [中文](README.zh-CN.md) · [Deutsch](README.de.md)

[![test](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml/badge.svg)](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml) [![PyPI](https://img.shields.io/pypi/v/boobook-watch)](https://pypi.org/project/boobook-watch/)

> Interfaces may still change.

boobook-watch is for small teams that rent GPU machines and run multi-step jobs (generate → train →
evaluate) while nobody is watching. Its one goal: **a machine must never sit idle and billed without anyone
knowing.** It is pure Python standard library (`pip install` adds nothing else; on a GPU machine `boobook up` copies the package), it
pushes nothing by default, and it never needs a service to be reachable.

It grew out of a multi-week project in which dozens of rented GPU machines ran evaluation and
data-generation chains around the clock; the rules below about leftover processes, restarts, refused plans and
"how to operate it" are what that run taught.

## ✨ What it does

![Left, without the owl: a robot asleep, a fallen robot nobody helps, an idle machine still billing in the corner. Right, with the owl: the fallen robot is back up, crates move along the row, the idle cabinet is switched off](docs/img/boobook-before-after.jpg)

![The six features](docs/img/boobook-features.en.jpg)

<!-- features:start (generated from docs/img/captions.json) -->

**Core** (always on):

- **Relay** – One step done, the next one starts. [how-it-works.md](docs/how-it-works.md)
- **Self-rescue** – Crash, retry, sweep, fall back. [recovery.md](docs/recovery.md)
- **Patrol** – One board for every machine. [patrol.md](docs/patrol.md) · [steward.md](docs/steward.md)

**Optional** (each one a switch, off by default):

- **Card check** – Check new machines first. [plan-schema.md](docs/plan-schema.md#intake-card-admission)
- **Someone else on the card** – Spot who else is on the card. [noise.md](docs/noise.md) · [snapshot.md](docs/snapshot.md)
- **Shutdown** – Stop on time, shut down on the flag. [release.md](docs/release.md) · [config.md](docs/config.md#optional-deadlines-release-outside-jobs-patrol-checks-all-off-by-default)

<!-- features:end -->

Longer version: [docs/features-detail.md](docs/features-detail.md).

## 🧭 Deployment shapes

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

## 🚀 Five-minute start (one Linux GPU machine, no ssh)

```bash
pip install boobook-watch                 # Python ≥ 3.9, nothing else is installed
                                          # (from a checkout of this repo: pip install .)
boobook init                              # detects GPU, disks and time zone, asks ≤ 4 questions,
                                          # writes ~/boobook-deploy/ with a config and a two-step demo plan
boobook up local ~/boobook-deploy/plans/hello.json   # starts the watchdog and registers the chain as expected
boobook patrol                            # reads the machine and writes the board; exit 0 / 1 / 2
cat ~/boobook-deploy/patrol_out/board.md  # the chain while it runs, then ALL_DONE after about two minutes
```

What you just saw: the watchdog ran step 1, waited for its *done flag*, checked the GPU was empty, ran step 2,
and wrote `ALL_DONE`. Now break it on purpose — `boobook box stop --chain hello`, or delete a done flag and
start again — and run the patrol: the board says what happened and what you must do. A chain stopped with
`box stop` counts as stopped by hand: the patrol no longer expects it to run (details: [docs/operating.md](docs/operating.md)).
Rows of chains that have ended are cleared with `boobook expect prune` (backup first); `boobook doctor --host H` checks the deploy on a machine ([docs/operating.md](docs/operating.md)).
`boobook doctor` says what works on this computer (WSL and containers cannot list GPU processes).

**Your own jobs:** copy `plans/hello.json`, put your commands in `cmd`, and end each one with
`&& touch "$BOOBOOK_DONE"` (exit code 0 alone does not count as done).
**More machines:** add their ssh aliases (the `Host` names of your own `~/.ssh/config`; the tool stores no
addresses, ports or keys) to `~/boobook-deploy/hosts.tsv` and use `boobook up <alias> PLAN`.
**Your computer sleeps at night:** see `docs/relay.md` (advanced).
Every command is `boobook <command>`; the older `boobook-<command>` names still work.

## 🧪 Try the failure cases on one computer

A leftover process, an idle step, a fallback: `docs/try-local.md`.

## ⚙️ Configuration

One JSON file (`docs/config.md`); plan format in `docs/plan-schema.md`. Messages in English or Chinese (`lang`).
Noise floor and free-card table: `docs/noise.md`.
Optional, off by default: deadlines, marker-driven release, outside jobs resumed once, extra patrol checks (`docs/config.md`, "Optional: deadlines, release, outside jobs, patrol checks").

**Time:** you choose one IANA zone (`display_tz`; `boobook init` fills in your computer's). Every machine shows
and reads times in it: `boobook-up` copies it to the machine, times without an offset (`plan_end: "08:30"`) are
read in it and stored once as an absolute time, files store epoch seconds or ISO 8601 with offset, and a machine
whose clock runs in another zone says so once in its events.

## 🔔 Alerts

Default: files only (`events.log`, `status.json`, the board). Optional sinks, all off by default and fed only
after de-duplication: file, e-mail, wandb, webhook (`docs/notify/`). Why we default to not pushing:
`docs/design.md`, "Alerts".

## 🛠️ Operating it

How a chain is hung, handed over and watched: `docs/how-it-works.md`. Operating rules: `docs/operating.md`. `boobook-done` and the optional agent steward: `docs/operating.md`, `docs/steward.md`.

Five habits the long run taught, and the one boundary no tool on the machine can fix: `docs/operating.md`.

## Platforms and agents

| Platform | Patrol (your computer) | Watchdog (GPU machine) |
|---|---|---|
| Linux | 🟡 test suite green on CI (Ubuntu, Python 3.9–3.13) | ✅ 2026-11: multi-day runs on rented Linux GPU machines (containers), started over ssh |
| WSL2 | ✅ 2026-11: patrolled remote GPU machines over ssh from WSL2 | ✅ 2026-11: local GPU test (one consumer GPU); WSL cannot list GPU processes, `doctor` says so |
| macOS | 🟡 POSIX only (ssh, flock); not tested, no CI | ❌ local `up` is Linux-only |
| Windows (native) | ❌ needs `fcntl` and POSIX process groups; use WSL2 | ❌ same |

✅ tested (evidence) · 🟡 inferred (reason) · ❌ unsupported · ❔ not tested. “CI” means a GitHub-hosted runner, not a real machine of that kind.

boobook itself does not depend on a code agent. The optional steward runs a command you configure (examples for `opencode run` and `claude -p` in [docs/steward.md](docs/steward.md)); which agents were run for real as steward is ❔.

## ✅ Tests

```bash
python3 -m unittest discover -s tests -t tests
bash tests/selftest_1111/run_all.sh   # restart / preflight / crash-retry self-tests (messages in Chinese)
python3 tools/privacy_scan.py         # must report 0 findings before anything is published
```
Tests run offline on one Linux computer, need no GPU and use the example config; ssh / scp are replaced by
fakes. They pin the design constraints: the probe is read-only, the relay trusts terminal state only, the relay
key refuses everything but the probe, leftover processes are swept, and the tree contains no private data.

**What the local tests do not cover:** real `nvidia-smi`, real ssh / scp, container PID namespaces, provider
shutdowns and a relay patrol over the network. **Tried on real machines so far:** two rented single-GPU container
machines (one NVIDIA L40S, one L40). On the first, a two-step chain started over ssh with `boobook up` ran to
ALL_DONE, `boobook box stop` stopped a chain within one round, the ssh patrol board and its free-card table matched
the machine, GPU memory under host PIDs the container cannot see showed as unidentified, and the intake check
passed 4/4; on the second, the intake hardware check and a 60 s CUDA load passed. Not tried yet: a relay patrol over
the network, a provider shutdown, many machines at once. Before you trust the release on a fleet, run one full chain
on one of your machines and one relay round against it.

## ⚠️ Limits

- Watchdog: Linux only (`fcntl`, `/proc`, `setsid`). Patrol: any POSIX system with ssh.
- GPU readout: NVIDIA (`nvidia-smi`) or none; other vendors need a backend.
- Inside containers GPU PIDs may belong to the host namespace; such memory is shown as "unidentified" and is not
  counted as contention while one of your chains watches that card. GPU memory is judged per card.
- It cannot shut a machine down unless you give it a command (`on_chain_end`).
- The intake and noise-floor modules have been through independent code reviews; on real machines the intake check
  has run on the two machines above, and the noise floor only saw a card where it could not set a baseline (marked
  "unseen").

## Related tools

Four small tools from the same workflow. Each works on its own.

- [wombat-gate](https://github.com/liyifreddy/wombat-gate): queues Git commits from agents sharing one working tree, each commit limited to named paths.
- [dingo-pack](https://github.com/liyifreddy/dingo-pack): admits heavy jobs on one machine under memory limits and flags processes stuck in the kernel.
- [boobook-watch](https://github.com/liyifreddy/boobook-watch) (this repo): keeps unattended GPU job chains on rented machines moving and says when one stops.
- [shepherd-dispatch](https://github.com/liyifreddy/shepherd-dispatch): runs several CLI coding agents in tmux from one operator agent, with an inbox and resume after restarts.

## 📄 License

MIT, see [LICENSE](LICENSE).
