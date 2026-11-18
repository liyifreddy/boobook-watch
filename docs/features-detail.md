# What it does, in detail

The README lists the six features in one line each (same order as the feature figure). This page is the longer version.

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

## Figure captions and this list

The six one-liners in the three READMEs and the captions in the feature figure come from one file,
`docs/img/captions.json` (zh / en / de). Edit it there, then:

```bash
python3 tools/caption_image.py sync-readme                       # rewrite the README feature blocks
python3 tools/caption_image.py render BLANK.jpg --lang en         # -> docs/img/boobook-features.en.jpg (also zh, de)
```
`tests/test_caption_image.py` fails if a README block is out of date. The script needs Pillow and an open font
(a CJK one such as Noto Sans SC for `zh`); neither is a dependency of boobook-watch.
