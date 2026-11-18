# Self-rescue: crash, retry, sweep, fall back

Always on. What the watchdog does on its own when a step goes wrong, before anyone looks.

- **Crash → retry.** Exit codes 139 / 134 / 137 and SIGSEGV / SIGABRT re-run the same step a limited number of
  times (`max_retries` per step, `docs/plan-schema.md`).
- **Sweep.** Every process a step starts carries `BOOBOOK_CHAIN` / `BOOBOOK_STEP`. After each attempt, after a
  stop and at the chain's end, whatever still carries the tag gets SIGTERM, then SIGKILL, and is reported; if
  something survives SIGKILL, no new step starts (`docs/plan-schema.md`, "Leftover processes").
- **Fall back.** A step that still fails switches to the fixed fallback written in the plan.
- **Idle and disk.** A step idling on the GPU is stopped; a low disk pauses the chain.
- **Restart keeps evidence.** The previous run's terminal flags are renamed `*.keep_<stamp>`, never deleted
  (`docs/plan-schema.md`, "Restart").
- Every incident is one sentence: where · what happened · what it did · what you must do · which file.

Try each case on one computer: [try-local.md](try-local.md).
