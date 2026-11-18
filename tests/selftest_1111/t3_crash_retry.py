# -*- coding: utf-8 -*-
"""改动 3 · rc=137（OOM / 被外面 kill）算崩溃重跑；接管中没写 done 的（rc=None）也算崩溃重跑。"""
import os
import subprocess
import sys
import time

from common import Temp, check, home_of, make_cfg, read_json, run_watchdog, write_plan
from boobook_watch import probe as P
from boobook_watch.watchdog import is_crash


def main():
    # ---- the rule itself
    crs = [139, 134, -11, -6]            # a config that still lists only the classic crash codes
    check(is_crash("exit", 137, False, crs) is True, "rc=137 没写 done -> 崩溃重跑（配置里没写 137 也算）")
    check(is_crash("exit", None, False, crs) is True, "接管中（rc=None）没写 done -> 崩溃重跑")
    check(is_crash("exit", None, True, crs) is False, "接管中写了 done -> 不算崩溃")
    check(is_crash("exit", 139, False, crs) is True, "rc=139 -> 崩溃重跑（原样保留）")
    check(is_crash("exit", 1, False, crs) is False, "rc=1 普通失败 -> 不重跑")
    check(is_crash("exit", 0, False, crs) is False, "rc=0 但没写 done -> 不算崩溃（no_done）")
    check(is_crash("exit", -9, False, crs) is True, "rc=-9（步的进程本身被 SIGKILL / OOM）没写 done -> 崩溃重跑")
    check(is_crash("stopped", 137, False, crs) is False, "人为停下的 -> 不算崩溃")

    # ---- end to end, a real chain in /tmp: first try exits 137, the re-run writes its done flag
    with Temp() as tmp:
        cfg, cfg_path = make_cfg(tmp)
        counter = os.path.join(tmp, "try")
        done = os.path.join(tmp, "s1.DONE")
        cmd = ("n=$(cat %s 2>/dev/null || echo 0); echo $((n+1)) > %s; "
               "if [ $n -eq 0 ]; then echo 'simulated OOM'; exit 137; fi; echo ok > %s" % (counter, counter, done))
        plan = write_plan(tmp, "st_crash137", [{"name": "s1", "cmd": cmd, "done": done}])
        r = run_watchdog(cfg_path, plan)
        home = home_of(cfg, "st_crash137")
        st = read_json(os.path.join(home, "status.json"))
        check(r.returncode == 0, "跑完退出码 0（rc=%s stdout=%r）" % (r.returncode, r.stdout[-200:]))
        check(os.path.exists(done), "重跑这次写下了 done")
        check(st["results"].get("s1") == "ok", "这步最终记 ok：%s" % st["results"])
        rcs = open(os.path.join(home, "pids", "s1.rc"), encoding="utf-8").read()
        check("rc=137" in rcs, "pids/s1.rc 记下了 rc=137")
        check("try2" in rcs, "同一个 done 下重跑了第二次（try2）")
        ev = open(os.path.join(home, "events.log"), encoding="utf-8").read()
        check("rc139" in ev and "137" in ev, "events.log 有一条崩溃重跑（rc139 类）且写明 137")

    # ---- end to end: an adopted process (watchdog restarted) that dies without a done flag gets a re-run
    with Temp() as tmp:
        cfg, cfg_path = make_cfg(tmp)
        done = os.path.join(tmp, "s1.DONE")
        plan = write_plan(tmp, "st_adopted", [{"name": "s1", "cmd": "echo ok > %s" % done, "done": done}])
        home = home_of(cfg, "st_adopted")
        os.makedirs(os.path.join(home, "pids"))
        sleepy = subprocess.Popen(["bash", "-c", "sleep 3"], start_new_session=True)
        with open(os.path.join(home, "pids", "s1.pid"), "w") as f:
            f.write("%d %s main 1\n" % (sleepy.pid, P.proc_start(sleepy.pid)))
        r = run_watchdog(cfg_path, plan)
        st = read_json(os.path.join(home, "status.json"))
        rcs = open(os.path.join(home, "pids", "s1.rc"), encoding="utf-8").read()
        check(r.returncode == 0, "跑完退出码 0（rc=%s）" % r.returncode)
        check("adopted" in rcs and "rc=None" in rcs, "接管的那次记下 adopted rc=None")
        check(st["results"].get("s1") == "ok", "接管没写 done 之后重跑成功：%s" % st["results"])
        check("try2" in rcs, "接管之后确实重跑了一次（try2）")
    print("t3_crash_retry: PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print("t3_crash_retry: FAIL - %s" % e)
        sys.exit(1)
