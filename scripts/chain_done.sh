#!/bin/sh
# chain_done.sh <watch_home> <chain>   — exit 0 when the chain has really ended, 1 while it has not.
#
# Why this exists: waiting on several flags with `ls ALL_DONE CHAIN_FAIL STOPPED` returns non-zero
# as soon as ONE of them is missing, so a loop written that way waits for ever (seen in practice: the
# backup never started and one file was never uploaded). Any single terminal flag ends the chain,
# so ask "does at least one exist", not "do all exist".
#
# Only the three terminal flags count. STOP is a *request*: `boobook-box stop` writes it first and
# the watchdog then kills the step, finishes writing and writes STOPPED. Treating STOP as "done"
# would let a backup copy half a chain.
#
#   while ! chain_done.sh ~/boobook/chains my_chain; do sleep 60; done
#
# Read-only; no output on success.
home=${1:?watch_home}
chain=${2:?chain}
dir="$home/$chain"
[ -d "$dir" ] || { echo "no such chain dir: $dir" >&2; exit 2; }
for f in ALL_DONE CHAIN_FAIL STOPPED; do
    if [ -e "$dir/$f" ]; then
        exit 0
    fi
done
exit 1
