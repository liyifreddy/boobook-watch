# Machine snapshots: what else was on the machine?

Readings taken while somebody else's process shares the GPU or saturates the CPU are not comparable. The
watchdog writes a snapshot at every step start and end (`<chain dir>/snapshots/<step>_<start|end>_try<N>.json`,
plus a copy in the plan's / step's `snapshot_dir`), and `boobook-snapshot --out RUN_DIR/x.json --tag EXP` takes
one by hand. Put them next to the experiment record; the `exp_id` field ties them together.

Each snapshot holds: GPUs (utilisation, memory); every GPU process labelled `ours` (its process group was
started by a chain under `watch_home`), `visible` but not ours, or not visible (another container or the
host namespace: containers often report host PIDs); 1-minute load vs CPU count; the busiest processes over
`cpu_sample_s` (user, CPU %, command, ours or not); memory; disks; and `contention`: a list of reasons
(`gpu` memory not ours above `other_gpu_mem_mb`, `cpu` not ours above `other_cpu_pct`, `load` per CPU above
`load_per_cpu`). An empty list means nothing was seen, not that nothing was there.

The patrol shows the same picture per host (load line, ⚠️ "other load on the machine") and keeps every round
in `history/patrol_<date>.jsonl`, so a run's time window can be checked afterwards.
