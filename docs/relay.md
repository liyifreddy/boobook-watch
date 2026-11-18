# Relay patrol and the restricted key (advanced)

Only for when your own computer is off at night and the machines are elsewhere; one computer watching itself
(`local`) or a computer that stays on needs none of this. A forced command cannot expand `~`: set
`relay.python`, `relay.probe_path` and `relay.allowed_root` to absolute paths on the machines
(`allowed_root` defaults to the parent of `watch_home`, which is only usable once that is absolute).

1. On the relay machine, create a dedicated key (your choice of name/path); never copy an existing private key there.
2. `boobook-relay keyline --pub "<the .pub line>"` prints one `authorized_keys` line: `command=` allows only
   `python3 -I <probe_path> DIR...` with every DIR under `allowed_root`, no `..`, only `[A-Za-z0-9_./-]`;
   plus `no-port-forwarding,no-agent-forwarding,no-pty,no-X11-forwarding,no-user-rc`.
3. Copy `boobook_watch/probe.py` to `relay.probe_path` on each machine (check its sha256 matches yours).
4. Append the printed line to each machine's `authorized_keys`; put host / port / user in an ssh_config **you**
   keep on the relay and point `relay.ssh_config` at it.
5. `boobook-relay check HOST` must print "probe ok" and "refused yes" for every other use of the key.
6. `boobook-relay cron` prints a crontab line (flock + every 30 min); install it yourself.
7. In the morning pull `history/` back and read `boobook-board history/patrol_<date>.jsonl --timeline`.

No `from=` restriction is added: behind a NAT gateway the machine sees the gateway's address, not the relay's.
If your platform shows the real source address, add `from="..."` yourself. Machines that are re-created may lose
their `authorized_keys`; the board then reports "authentication failed".

## "How long has the local patrol not run?"

The relay cannot see your computer, so the local patrol tells it: after every local round the patrol writes
`<out_dir>/local_patrol.json` and, if `patrol.heartbeat_push` is set (e.g. `["scp", "-q", "{file}",
"relay:boobook/local_patrol.json"]`), copies it to the relay. Point the relay's `relay.local_heartbeat_file` at
that path: when it is older than `relay.local_stale_min` (default 60) the relay board gets a ⚠️ "local patrol has not
run for …"; when it is missing or unreadable the board says so too. Each relay round also writes
`board_latest.md` next to `board.md`; `history/board_<date>.md` and `history/patrol_<date>.jsonl` keep every round
(`boobook-board history/patrol_<date>.jsonl --at 03:30`).
