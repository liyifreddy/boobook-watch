#!/usr/bin/env bash
# Self-tests for steps preflight / refused-plan expect rows / crash retry / restart keep / start refuses. Local /tmp only.
#   bash tests/selftest_1111/run_all.sh
set -u
here="$(cd "$(dirname "$0")" && pwd)"
rc=0
for t in t1_steps_preflight t2_expect_refused t3_crash_retry t4_restart_keep t5_start_refuses; do
  echo "== $t"
  ( cd "$here" && python3 "$t.py" ) || rc=1
done
echo "== done (rc=$rc)"
exit $rc
