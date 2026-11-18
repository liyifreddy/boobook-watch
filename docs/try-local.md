# Try the failure cases on one computer


No second machine and no ssh: one Linux (or WSL2) computer with an NVIDIA GPU, and a `python3` with PyTorch +
CUDA for the demo load `examples/local/gpu_load.py` (boobook-watch itself needs only the standard library).

```bash
mkdir -p ~/boobook-try/out && cp examples/local/* ~/boobook-try/
printf 'localhost\tyes\tthis computer\n' > ~/boobook-try/hosts.tsv
C=~/boobook-try/boobook.local.json
boobook box --config $C start ~/boobook-try/two_steps_gpu.json   # returns once the watchdog has registered
boobook box --config $C show --chain try_two_steps
boobook patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
until scripts/chain_done.sh ~/boobook-try/watch try_two_steps; do sleep 10; done
boobook box --config $C start ~/boobook-try/idle_and_leftover.json
until scripts/chain_done.sh ~/boobook-try/watch try_idle_and_leftover; do sleep 10; done
boobook patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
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

