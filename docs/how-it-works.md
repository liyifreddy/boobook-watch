# How it works: hanging a chain, handing over between steps, who watches whom

A **chain** is an ordered list of steps (a plan file) that should run one after another on one GPU machine,
usually overnight, with nobody watching. This page follows one chain from your computer to its end, then shows
who keeps an eye on what, and where the news goes when something breaks.

```
 your computer                                     GPU machine
 ─────────────                                     ───────────
 plan.json ──► boobook-up HOST plan.json
                │ 1. add a row to expect.tsv  ("this chain should be running until …")
                │ 2. copy code + plan + machine config ──────────►  ~/boobook/code/
                │ 3. boobook-box start plan.json ────────────────►  watchdog (one per chain)
                │      returns 0 only after the watchdog                │ registers: status.json + events.log
                │      has registered                                    ▼
                │                                                   step 1 ──done flag──► step 2 ──► … ──► ALL_DONE
                │                                                      │ crash: re-run (≤ crash_retries)    │ or CHAIN_FAIL
                │                                                      │ failed: fallback command            │ or STOPPED
                │                                                      ▼                                     ▼
 boobook-patrol (cron / guard) ─── ssh, read-only probe ─────────►  status.json · events.log · flags · GPUs · disks
                │
                ▼
 board.md  (⛔ act now / ⚠️ look / ✅ rest, exit code 0/1/2) ──► you, a notify sink, or (optional) the steward agent
                │                                                         │
 relay patrol (always-on box, cron) ── same probe, restricted key ──►     │ ACTION lines, whitelist only
                │                                                         ▼
 board_latest.md + history/ (what happened at night, with times)    steward.md journal
```

## 1 · Hanging a chain on a machine

1. **Plan.** One JSON file per chain (`docs/plan-schema.md`): chain name, owner, planned end, and for each step a
   command, the GPUs it needs, a **done flag** (a file the step writes only when it really finished), and
   optionally a fallback command. A plan that misses any of these is refused before anything starts.
2. **`boobook-up HOST plan.json`** (your computer):
   - first writes a row into the **expect file** — "chain X on host H, owner O, should end at T". From now on the
     patrol knows the chain *should* exist, so "it never started" is reported, not silently missed. A refused
     plan also gets a row saying why;
   - copies the code, the plan and a small machine config to the machine (patrol and notify secrets stay with you);
   - runs `boobook-box start` there, which returns only after the watchdog has **registered**: written
     `status.json` and a first `events.log` line. That line is the test alert: if the board shows it, the
     channel works.
3. **The watchdog** (on the machine, one per chain, standard library only) takes it from there. It needs neither
   your computer nor the network.

## 2 · Handing over from one step to the next

The watchdog starts step *n+1* only when all of these hold:

| Condition | Why |
|---|---|
| step *n* has **ended by itself and written its done flag** (or was judged failed) | exit codes lie both ways; a log word or a claim file is never trusted |
| no `STOP` file, no `DISK_LOW` | a human asked to stop / a disk is below its threshold |
| the GPUs of step *n+1* are **readable and empty** (memory below `empty_mem_mb`) | two jobs on one GPU ran ten times slower; an unreadable GPU is never "empty" |
| (if configured) the card's intake credential still matches | the environment has not changed under the chain |

What happens when a step goes wrong:

- **Crash** (rc 139 / 134 / 137 / SIGSEGV / SIGABRT, configurable): re-run the same command unchanged, at most
  `crash_retries` times.
- **Failed** (any other non-zero, or no done flag): run the plan's **fallback** command if there is one, so the
  night is not lost; otherwise, with `continue_on_fail`, go on to the next step (a step with `needs_ok` is skipped).
- **Idle**: the step's GPUs below `idle_util` for `idle_min` minutes → stopped and counted as failed.
- **Stuck log**: reported, never killed.
- **GPU busy with someone else**: wait up to `empty_wait_min`, then start anyway with a ⚠️.
- **Watchdog or machine restarted**: the new watchdog adopts live step processes (PID and start time both
  match), skips steps whose done flag exists, and keeps the previous ending (`*.keep_<stamp>`).

The chain ends with exactly one terminal flag: **`ALL_DONE`**, **`CHAIN_FAIL`** (something failed for good) or
**`STOPPED`** (after a `STOP` request). `boobook-done CHAIN` exits 0 as soon as any one of them exists — use it,
not `ls` on all three, and not `STOP`. The optional `watchdog.on_chain_end` hook (e.g. a backup, or a release
call) runs after `ALL_DONE` / `CHAIN_FAIL`.

## 3 · Who watches whom

```
 steward agent (optional) ─── reads ───► board / last.json
        ▲ started after each round, lock = never overlaps
 guard / cron / relay cron ─── run ───► patrol
                                         │ ssh, read-only probe, every host in the host list
                                         ▼
                              watchdog on each machine ─── watches ───► its chain's steps
```

| Who | Watches | Catches | Cannot catch |
|---|---|---|---|
| **watchdog** (machine) | each step of its chain | crash, failure, idle GPU, stuck log, full disk, busy GPU | its own death; the machine being stopped |
| **patrol** (your computer) | every machine in the host list, against the expect file | dead watchdog (stale heartbeat), chain that never started, chain late past its planned end, unreachable machine, foreign GPU use, two chains on one machine | anything while your computer is off |
| **relay patrol** (always-on box) | the same, every 30 min | the same, at night; also "the local patrol has not run for N min" | nothing on the machine can be changed: its key only runs the probe |
| **guard / cron** | the patrol itself | a patrol that stopped running (`flock` keeps rounds from piling up) | — |
| **steward agent** (optional, off) | the whole board, once per round | patterns a rule does not name; writes notes, may run *listed* actions | it does not change any state the rules decide (`docs/steward.md`) |

No layer relies on the one it watches to report its own death: the watchdog cannot see itself die, so the
patrol reads its heartbeat; your computer sleeps, so the relay patrols; the relay could die too, so the local
patrol tells it when it last ran and the relay board shows the gap.

## 4 · Where the news goes when something breaks

1. **On the machine**: the watchdog writes one line into `events.log` (where · what · what it already did · what
   a human must do · which file to read) and updates `status.json`. Same alert at most once per dedup window,
   at most `hourly_cap` per hour (⛔ never capped). If a notify sink is turned on (file, e-mail, webhook,
   wandb; all off by default), it gets the line too.
2. **Next patrol round**: the probe reads `status.json`, `events.log`, flags, GPUs and disks; the board lists it
   under ⛔ or ⚠️ with the host, the chain, the owner and the file to read. The board's exit code (2 / 1 / 0)
   lets a script or an agent react.
3. **History**: every round is appended to `history/patrol_<date>.jsonl`; `boobook-board … --timeline` shows when
   a problem began and ended — this is what you read in the morning.
4. **Steward (if on)**: reads the board, writes its judgement to `steward.md`, may run a listed action; refused
   requests are logged too.
5. **A human** acknowledges with `boobook-box ack --by NAME --note TEXT`; the board then names who handled it.
   An ended chain with unacknowledged alerts gets one ⚠️ "acknowledge or remove from the expect file".
