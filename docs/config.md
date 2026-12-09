# Configuration

One JSON file; `boobook init` writes one (or start from `examples/boobook.example.json`). Lookup: `--config PATH`
→ plan `"config"` → `$BOOBOOK_CONFIG` → `./boobook.json` → `~/.config/boobook/config.json` (`boobook init` links it
to the config it writes, when nothing is there yet) → built-in defaults (`boobook_watch/config.py`, every key
commented there).
Relative paths in `patrol.hosts_file`, `patrol.expect_file`, `patrol.out_dir` and `relay.ssh_config` are resolved
against the file's directory.

`boobook up` gives each machine its own small config (`plans/<chain>.config.json`): `lang`, `messages`,
`display_tz`, `watch_home`, `own_users`, `gpu`, `disks`, `watchdog`, three contention thresholds, and `notify`
only if `up.send_notify` is true. Patrol commands and relay settings never go to the machine.

| Key | Default | Meaning |
|---|---|---|
| `lang` | `en` | `en` or `zh` message templates; `messages` overrides single templates |
| `display_tz` | `null` in the example; `boobook init` fills it | ONE IANA zone chosen by the user (e.g. `America/Chicago`). All machines show and read times in it; `boobook-up` copies it to the machine (if it is empty there, up uses your computer's zone). An invalid name stops the tool at start. Empty on a machine = that machine's own zone, with a note in events.log |
| `host` | `null` | how this machine names itself in alerts (default: hostname) |
| `default_owner` | `null` | owner used when a plan names none (`boobook init` fills `$USER`); with neither, `boobook up` refuses the plan |
| `watchdog.empty_mem_mb` / `empty_auto_margin_mb` | 2000 / 1024 | a GPU counts as empty below this many MB. `"auto"` = the memory the GPU held when the watchdog started (a desktop, a display server) + `empty_auto_margin_mb`, fixed for the chain's life; `boobook init` writes `"auto"`. Something else already running on the card at start is counted into the baseline |
| `watchdog.idle_util` | 5 | idle self-stop threshold (%); a GPU that drives a desktop jumps above 5 % now and then, so `boobook init` writes 25 there |
| `patrol.local_hosts` | `["local"]` | host names that mean this computer: the patrol probes it and `boobook up` starts chains on it without ssh or copying (Linux only for `up`) |
| `watch_home` | `~/boobook/watch` | where chain directories live on the GPU machine |
| `own_users` | `[]` | users whose processes count as "ours" in snapshots |
| `gpu.backend` | `auto` | `auto` / `nvidia` / `none` / `fake` (tests: `fake_file` JSON) |
| `disks` | `{"/": 1500}` | disk guard: path → minimum free MB, one threshold per disk (e.g. system `/` 1500, data disk 5000); every path must exist; plan may override |
| `watchdog.*` | see file | tick, dedup window, hourly cap, idle / crash / stale / empty-wait knobs, `on_chain_end` hook |
| `watchdog.gpu_unknown_policy` / `gpu_unknown_wait_min` | `wait` / 20 | a GPU step whose GPUs cannot be read: `wait` (⛔, never starts until the readout is back) or `start_after` (⛔, starts after the wait). CPU-only steps: `"gpus": []` or `"gpu_check": false` |
| `watchdog.home_min_free_mb` | 200 | free space the chain directory's disk must keep before a new step starts (logs and status must stay writable) |
| `watchdog.require_first_episode` / `first_episode_wait_min` | `false` / 30 | first-episode readout gate (`docs/plan-schema.md`): `true` refuses a plan without `first_episode`; how long the gated step may run without a complete readout |
| `watchdog.first_episode_require` | `[{"path": "ok", "op": "true"}]` | what the first-episode readout must say: rules on dotted paths, `op` = `true` / `not_null` / `present`. An unknown op or an empty list `[]` refuses the start (an empty list would pass every first episode; to drop the gate, leave `require_first_episode` off and give no `first_episode`) |
| `intake.require_intake` | `false` | `true` = an ordinary chain needs this card's passed intake credential (`<watch_home>/_intake/credential.json`) whose fingerprint still matches; checked by `boobook-up`, `start`, `run` and before every new process. Turn on only after every entry point on the card is the new one |
| `intake.collect_cmd` / `readout_cmd` | `null` | intake protocol commands; templates with `{out}` (the fresh run dir, shell-quoted), `{seeds}`, `{rounds}`, `{run_id}`. `readout_cmd` must write `{out}/readout.json` (see plan-schema "Intake") |
| `intake.seeds` / `rounds` / `pass_min` / `tools_version` / `gpus` | `[]` / 3 / `null` (must be set) / `null` / `[0]` | the protocol: exactly `rounds` rounds of exactly these starts; pass = total exactly `rounds × len(seeds)` and passed ≥ `pass_min`; `tools_version` set = the readout must name that version |
| `intake.episodes` | `null` | the collect step's per-episode JSONL (`{"file": "{out}/...", "id": [...], "t_start", "t_end"}`), source of the intake baseline |
| `intake.env_sh` / `python` / `instance_id_cmd` | `null` / `python3` / `null` | fingerprint: the interpreter and `pip freeze` are read after sourcing `env_sh`; `instance_id_cmd` prints the instance id (unset = fingerprint unknown) |
| `intake.fingerprint_paths` / `fingerprint_exclude` / `scan_timeout_s` | `[]` / `[]` / 300 | `{"root", "mode": "content"\|"stat", "include", "exclude"}` or `{"file"}`. Exclusions win: at any depth caches (`__pycache__/`, `*.pyc`, ...), `.git/`, `*.log`, `_intake/`; directly under the root only `runs/`, `rec/`, `out/`, `outputs/`, `tmp/`, `logs/` (a deeper directory with one of these names is code and counts; `"default_exclude": false` on an entry drops these); the watch home is always excluded. The `env_sh` file is always part of the fingerprint. Unreadable or timed-out scan = fingerprint unknown = refused |
| `intake.enabled` | `false` | card check on top of the intake (docs/plan-schema.md "Card check"): part 1 `hw` reads, per GPU, uncorrectable ECC (volatile / aggregate), row remapping pending / failure and hardware Xids on that GPU's PCI address; part 2 compares the protocol's per-GPU numbers with the card's baseline. Bad GPUs go into the credential's `bad_gpus`; a chain asking for one is refused, the other GPUs stay usable. Off = the intake behaves exactly as before |
| `intake.hw_required` | `null` (= same as `enabled`) | with the card check on: no credential unless the `hw` part could run (nvidia-smi readable) and at least one protocol GPU is not bad. A value that cannot be read (ECC `N/A`, dmesg not readable in a container) is recorded as unknown, never as bad |
| `intake.proto_tol` | `0` | part 2: largest allowed absolute difference, per start, between a GPU's number and the baseline |
| `noise.enabled` / `slow_pct` / `window` / `k` / `require_pmon` | `false` / 30 / 3 / 5 / `false` | compute noise floor (records and marks yellow, never blocks): a step's episodes are slow when the median of the last `window` is above the baseline median by more than `slow_pct` %; the baseline is the first `k` exactly timed episodes (or the intake's) |
| `noise.card_floor_mb` / `foreign_mem_mb` | 500 / 1024 | memory reconciliation, per watched card: `used − card_floor_mb − every listed GPU process` above `foreign_mem_mb` is foreign load when our step's processes were listed, and "cannot tell" (unseen: not clean, not known disturbed) when our step runs there but nothing is listed (WSL, many containers). A card that drives a desktop idles at ~1.9 GB: raise `card_floor_mb` to about 2000. Details: [noise.md](noise.md) |
| `board.gpu_table` / `busy_util` | `false` / 10 | patrol board gets a free-card table: per card utilisation · memory · our chain/step · foreign load · bad card, then the free-card count. A card is free when it is not bad, carries nothing of ours, no foreign load and utilisation ≤ `busy_util` % |
| `watchdog.legacy_state_words` | `false` | `true` = status.json `state` carries the v1 display words (code in `state_code`), for readers written for v1 |
| `patrol.hosts_file` | `hosts.tsv` | `alias <TAB> yes/no <TAB> note`; aliases resolve through **your** ssh config. This list (or `hosts_cmd`, or `--hosts`) is the whole list: a host that only appears in the expect file is named on the board as "not patrolled" and never contacted |
| `patrol.hosts_cmd` | `null` | alternative: a shell command printing one alias per line (e.g. extract from your own inventory) |
| `patrol.expect_file` / `expect_columns` | `expect.tsv` / host, chain, home, plan_end, owner, note | what should be running; a header row in the file overrides the column order |
| `patrol.ssh` | `ssh -o BatchMode=yes -o ConnectTimeout=25` | how to reach machines; no host, port or key is stored by the tool |
| `patrol.*_s`, `other_*`, `load_per_cpu` | see file | board thresholds (heartbeat, log, ETA, contention) |
| `patrol.out_dir` | `patrol_out` | `board.md`, `last.json`, `history/` |
| `patrol.one_chain_per_host` | `true` | more than one running chain on a machine -> ⚠️ contention naming the owners |
| `patrol.mark_ended` | `false` | on: each patrol round writes `[done]` / `[failed]` / `[stopped]` (and the time) at the start of the expect note of a chain that has ended on its machine, keeping the old note after `|`. Off or on, an ended chain (ALL_DONE / CHAIN_FAIL / STOPPED, or a marked note) is never reported as "should be running"; `boobook expect prune` clears such rows (docs/operating.md) |
| `patrol.ended_grace_min` | 60 | a chain that ended longer ago with unacknowledged alerts shows ONE ⚠️ "ACK / deregister" instead of its ⛔ every round |
| `patrol.heartbeat_push` | `null` | command copying `local_patrol.json` to the relay after each local round (`{file}` = its path) |
| `relay.local_heartbeat_file` / `local_stale_min` | `null` / 60 | relay: where that file lands; older than this -> ⚠️ "local patrol has not run" |
| `watchdog.largest_dirs_budget_s` | 10 | when a disk is low, time spent finding its biggest directories (reported, never deleted) |
| `relay.*` | see file | restricted-key forced command: python path, probe path on machines, allowed directory root, your ssh_config |
| `up.code_dir` | `~/boobook/code` | where `boobook-up` copies the package on the machine (`~/` = the remote user's home). The package, `up.files`, the plan and its machine config go as one packed stream over one ssh; a short ssh first asks for the hash of the code sent last time (`<code_dir>/.boobook_pack.sha`) and for missing paths, and when nothing changed only the plan is sent. One line says what was sent, how many KB and how long it took |
| `up.files` | `[]` | extra files a chain needs on the machine, sent with the package by every `boobook up`: `[{"from": "proto", "to": "~/boobook/proto"}]` (`from` relative to the config's directory). Use it for the intake protocol scripts, so the first intake on a new machine does not fail for a missing script. `boobook doctor --host H` checks that they are there |
| `up.send_notify` | `false` | copy `notify` to the machine config; off = sink settings stay on your computer |
| `up.ssh_timeout_s` | 180 | each ssh step of `boobook up` gives up after this many seconds and says why (sshd sessions full, unreachable) instead of hanging. Events on the machine name it by the alias you gave `up`; each event also carries the machine's own `hostname` |
| `notify.sinks` | `[]` | optional pushes, see `docs/notify/` |

## Agent steward (`steward`, off by default)

After each patrol round, optionally start one agent command with the board and a guide; it may only run
actions you whitelisted. Off = the patrol is unchanged. Details: `docs/steward.md`.

| Key | Default | Meaning |
|---|---|---|
| `steward.enabled` | `false` | start the steward after every patrol round |
| `steward.cmd` | `null` | shell template; `{prompt_file}` `{round_dir}` `{board}` `{last_json}`; stdout = the agent's text. Make the agent's own tools read-only |
| `steward.guide` | `null` | the guide prepended to every prompt (start from `examples/steward_guide.en.md` / `.zh.md`) |
| `steward.timeout_s` / `max_lines` | 600 / 40 | agent time limit; lines of its text copied into `steward.md` |
| `steward.actions` | `{}` | whitelist: name → `"command {key}"` or `{"cmd": ..., "help": ...}`; values are plain tokens, shell-quoted; a value may not start with `-`, may not contain `..`, and an absolute path must lie under `watch_home` or the deploy directory. Write templates with `--` before the arguments |
| `steward.action_max_per_hour` / `action_timeout_s` | 1 / 300 | the same action with the same arguments at most this often per hour; time limit per action |
| `steward.action_max_per_round` | 2 | at most this many actions run in one round, whatever their targets; the rest are refused |
| `steward.out_dir` | `null` | default `<patrol.out_dir>/steward/` (journal, `actions.jsonl`, `rounds/`, `round.lock`) |
| `steward.detach` | `true` | the patrol starts the steward in the background and does not wait |

## Optional: deadlines, release, outside jobs, patrol checks (all off by default)

| key | default | meaning |
|---|---|---|
| plan `no_new_after` / `hard_stop_at` | absent | deadlines per chain; absent = off. See `docs/plan-schema.md`, "Deadlines" |
| `release.enabled` | `false` | `boobook-release`: on a machine, stop it when a marker says everything is saved. See `docs/release.md` |
| `release.markers` / `cmd` / `verify_cmd` / `interval_s` / `log` | `[]` / `null` / `null` / 600 / `~/boobook/release.log` | marker files; the provider's **stop** command (destroy is refused); an identity check that must exit 0 first |
| `external.enabled` | `false` | `boobook-external`: watch one long job started outside a chain, resume it once. See `docs/external.md` |
| `external.tick_s` / `retries` / `state_dir` | 60 / 1 / `~/boobook/external` | look interval; resumes allowed; where its events and status go |
| `patrol.stale_needs_cpu` / `stale_cpu_sample_s` | `false` / 20 | a quiet log counts as stuck only if the step's process group also used no CPU in that many seconds (reported, never killed) |
| `patrol.rate` | `false` | one line per chain: output files (plan `rate.glob`) in the last window and the one before; ⚠️ when it fell by more than half (from at least 4) |
| `patrol.cvd_check` | `false` | ⚠️ for a GPU process whose numeric `CUDA_VISIBLE_DEVICES` leaves out the card it runs on (compares nvidia-smi indices: set `CUDA_DEVICE_ORDER=PCI_BUS_ID` in your jobs on mixed-card machines) |
| `patrol.flock` | `false` | a round that finds the previous one still running (lock `out_dir/patrol.lock`) skips instead of overlapping |

The three patrol checks need the probe sent by the patrol (`stdin` mode); the relay's fixed probe command does not pass them.
