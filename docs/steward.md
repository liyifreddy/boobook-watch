# Agent steward (optional, off by default)

The watchdog and the patrol are deterministic rules; they never call a language model. The steward is an
optional extra: after each patrol round, boobook starts **one** agent command of your choice, hands it the
round's board and a written guide, and files what it says. It can also ask for a small set of repairs that
**you** listed in advance. With `steward.enabled: false` (the default) nothing here runs and the patrol behaves
exactly as before.

## Turn it on

```json
"steward": {
  "enabled": true,
  "guide": "steward_guide.en.md",
  "cmd": "opencode run -m <provider>/<model> \"$(cat {prompt_file})\"",
  "timeout_s": 600,
  "actions": {
    "restart_chain": {"cmd": "ssh -- {host} boobook-box start -- /data/boobook/plans/{chain}.json",
                       "help": "start the watchdog of a chain again (only after the board says its watchdog is gone)"}
  },
  "action_max_per_hour": 1,
  "action_max_per_round": 2
}
```

Start the guide from `examples/steward_guide.en.md` (or `.zh.md`) and edit it for your fleet.

`cmd` is a shell template. Placeholders (already shell-quoted): `{prompt_file}` (guide + round header + board),
`{round_dir}` (this round's archive directory, also the working directory), `{board}`, `{last_json}`.
Whatever the command prints on stdout is the steward's text. Other agents work the same way, for example
`claude -p --allowedTools Read < {prompt_file}`. boobook does not ship or prefer any provider.

**Read-only is your agent's job.** boobook only runs the whitelisted actions; it cannot stop an agent from
using its own tools. Configure the agent so its tools are read-only (or off), as in the `claude` example above,
or with your agent's permission settings. Never give it keys it does not need.

## What the agent is given

This goes to an outside agent, and through it possibly to a model provider, so know what it contains:

- your guide (`steward.guide`) and a short round header with the list of actions (their `help`, or the
  template when there is none);
- `board_steward.md` and `last_steward.json`, which the patrol writes next to `board.md` / `last.json` when
  the steward is on: the same judgement, but **every command line of a process is replaced by `-`**. What
  stays: machine aliases, chain names, owners and user names, GPU indexes, memory / utilisation / CPU / load
  numbers, times, disk free space, and your chains' status (including the step names and paths in it);
- `{board}` / `{last_json}` in `cmd` point to these two files, not to the full ones.

Processes of other people on the machine therefore never reach the agent with their arguments, and text that
someone else put on a command line cannot steer it. Your own plans' contents (step names, paths in status)
still do; keep secrets out of plans.

## What happens in a round

1. The patrol writes `board.md` / `last.json` (and the agent's copies, see above), then (if enabled) starts the steward in the background
   (`detach: true`), so the patrol never waits for the agent.
2. The steward takes `<out_dir>/round.lock` (non-blocking). If the previous round still holds it, this round
   is **skipped** with one line in the journal: rounds never pile up and never interrupt each other.
3. It writes `HEARTBEAT`, builds `rounds/<time>_<n>/prompt.txt`, runs `cmd` with `timeout_s`, saves
   `agent_out.txt`, and appends the agent's text (at most `max_lines` lines) to `steward.md`.
4. Every `ACTION: <name> key=value ...` line in the output is checked:
   - `<name>` must be a key of `steward.actions`; otherwise refused;
   - every value must be a plain token (`[A-Za-z0-9_.:/@+-]`) and the keys must be exactly the template's
     placeholders; otherwise refused;
   - a value may not start with `-` (no options), may not contain `..`, and an absolute path must lie under
     `watch_home` or the deploy directory (the folder of the config file); otherwise refused. Shell quoting
     stops shell syntax, not options, so **put `--` before the arguments in your templates** wherever the
     command accepts it (`ssh -- {host} ...`, `tail -n 5 -- {path}`);
   - at most `action_max_per_round` actions run in one round (different targets count together);
   - the same action with the same arguments may run at most `action_max_per_hour` times in the last hour;
   - then the template runs (values shell-quoted, `action_timeout_s`). Ran or refused, each request is one
     line in `steward.md` and one record in `actions.jsonl`.
5. `ROUND_END` and a closing line: `this round: agent rc · ran N · refused M`.

Default `out_dir` is `<patrol.out_dir>/steward/`. Run one round by hand (or from your own cron) with
`boobook-steward --once`.

## What it can and cannot do

| Can | Cannot |
|---|---|
| read the board and the patrol record | run any command that is not in `steward.actions` |
| write a judgement into the journal | pass shell syntax, options (`-x`), `..` or paths outside watch_home / the deploy dir |
| ask for a listed action, at most `action_max_per_hour` per hour per target and `action_max_per_round` per round | overlap with itself (lock) or delay the patrol (detached) |
| be wrong: its text is a report, not a state | change what the watchdog or patrol decides |

Its judgement never changes a chain's state; ⛔ / ⚠️ on the board come from the rules only. Treat the
steward like a junior on night duty: useful notes, a few pre-approved moves, everything else waits for a human.

## Good habits (learned on a long run)

- Keep the action list short; each action should be safe to repeat (starting a watchdog that is already
  running is refused by the watchdog itself).
- Ask the agent to quote the board line it acts on, and to check in the next round that the action worked.
- Read `steward.md` in the morning together with the board history; a steward that "did nothing" for many
  rounds while the board was red means its guide or command is wrong.
