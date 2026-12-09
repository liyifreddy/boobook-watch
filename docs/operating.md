# Operating a fleet: habits around the tool

boobook watches chains. Releasing machines, backups and your own helper loops are around it, and that is where
a long run lost the most time and data. These rules come from that run.

## 1 · Shutdown and release go by markers only

- A machine is released (stopped, destroyed, handed back) **only** when a marker file says so, e.g.
  `RELEASE_READY` written by the backup script after it verified the copy on the other side. "It can be shut
  down" said in a chat, a note or a memory does not count.
- **After the marker, no new file may appear.** Before releasing, list files newer than the marker in the
  output directories; if there are any, something is still writing: the backup is already stale, do not release.
- Wait for the chain's end with `boobook-done CHAIN` (any one of `ALL_DONE` / `CHAIN_FAIL` / `STOPPED`), never
  with `STOP` (a request written before the step was killed) and never with "all three flags exist":

  ```bash
  until boobook-done mychain; do sleep 60; done && ./backup.sh && touch RELEASE_READY
  ```

  Exit codes: 0 ended · 1 not yet · 2 no such chain directory (wrong name or wrong `--home`: fix it, do not loop on it).
- Put the release step behind the marker in a small loop on the machine (or in `watchdog.on_chain_end`), so it
  does not depend on someone being awake.

## 2 · Stop the watchers on a machine before you release it

- On a machine about to be released, first stop everything that watches or re-checks it: the chain
  (`boobook-box stop`), timers that would start an upload or a re-check, marker-waiting scripts, a steward
  action that could restart the chain. Otherwise they fire into a half-dead machine, or restart work on it.
- `boobook-box stop` marks the chain "stopped by hand": where the expect file is on the same computer (local mode,
  the patrol machine) its row's note becomes `[stopped] …`; on a GPU machine the patrol reads the chain's
  `STOP` / `STOPPED` flag. Either way the patrol no longer reports it as "should be running". `boobook up` of the same chain
  turns the note back to started.
- When you pause something (an upload, an external API), pause the timers and scripts that would trigger it too.
- Remove the chain's row from the expect file (or acknowledge it) once the machine is gone, so the board does not
  keep reporting "cannot connect".

## 3 · Clean your own background loops at the end of the day

A one-off `until ssh HOST test -e FLAG; do sleep 30; done` keeps polling long after the machine is gone, and
on some providers the address is reused by someone else's machine. At the end of the day list every background
loop on your computer (`jobs`, `ps -ef | grep ssh`, your cron) and stop the ones that point at released machines.

## 4 · What a watchdog on one machine cannot do

- If the provider stops the machine (billing, maintenance, host failure), **the watchdog dies with it** and can
  report nothing — not even its own death. Only a patrol from outside notices ("cannot connect" / heartbeat
  stale). Keep the local patrol on a schedule (cron or a guard loop), and the relay patrol at night.
- Do not let machines watch each other as the safety net: they tend to fail together (same provider, same
  billing, same network).
- A full disk can freeze the status file; the patrol reports that through the heartbeat age.

## 5 · Read every card on a schedule

Besides the patrol, read the per-GPU state of every machine on a fixed rhythm (e.g. every 30 min): utilisation
(two samples, take the lower), memory, whose processes, until when. Idle cards that get work at once are where
most of the saved money is.

## 6 · If the steward is on

- Keep its action list short and every action safe to repeat; a release is never a steward action.
- Read its journal (`steward.md`) with the board history each morning. See `docs/steward.md`.

## 7 · Clear the expect file of chains that have ended
A row of the expect file means "should be running". A chain that finished, failed or was stopped is never
reported as missing (the patrol sees ALL_DONE / CHAIN_FAIL / STOPPED, or the note starts with `[done]`,
`[failed]`, `[stopped]` or `[refused]`; with `patrol.mark_ended` on it writes those markers itself). To remove
such rows:

```
boobook expect list                 # every row: should-run, or why it is finished
boobook expect prune --dry-run      # what would go
boobook expect prune                # asks, copies the file to expect.tsv.bak-<time>, then removes those lines
boobook expect prune --yes          # the same without asking (scripts)
```

A row counts as finished when its note carries one of the markers above or the last patrol round
(`patrol_out/last.json`) saw the chain ended on its machine. Comment lines, the header and every other row stay
byte for byte. Run a patrol round first if you want the newest machine state to count.

## 8 · Is the deploy on a machine complete?
`boobook doctor --host H` (repeatable) asks H over ssh whether the package and every `up.files` target are there
and whether the code is the same as on this computer (by hash). Anything missing or changed is sent by the next
`boobook up H …`.
