# -*- coding: utf-8 -*-
"""改动 1 的接线：卡上 `start` 这一步真的会拒（相对 done；done 父目录是个文件），且不留下看门狗进程。
（父目录可写的正面/负面判定只在卡上做，本机起链不看。）"""
import os
import subprocess
import sys

from common import WATCH, Temp, check, make_cfg, write_plan


def start(cfg_path, plan_path):
    env = dict(os.environ, PYTHONPATH=WATCH, BOOBOOK_CONFIG=cfg_path)
    return subprocess.run([sys.executable, "-m", "boobook_watch.watchdog", "--config", cfg_path, "start", plan_path],
                          cwd=WATCH, env=env, capture_output=True, text=True, timeout=60)


def main():
    with Temp() as tmp:
        cfg, cfg_path = make_cfg(tmp)
        home = os.path.join(os.path.expanduser(cfg["watch_home"]), "st_start_refused")

        plan = write_plan(tmp, "st_start_refused", [{"name": "s1", "cmd": "true", "done": "out/s1.DONE"}])
        r = start(cfg_path, plan)
        out = r.stdout + r.stderr
        check(r.returncode == 2, "相对 done：start 拒（rc 2）")
        check("没起" in out and "第 1 步" in out and "绝对路径" in out, "拒的理由说清第几步、为什么：%s" % out.strip())
        check(not os.path.exists(os.path.join(home, "status.json")), "看门狗没有注册（没起任何东西）")

        afile = os.path.join(tmp, "afile")
        open(afile, "w").write("x")
        plan = write_plan(tmp, "st_start_refused2", [{"name": "s1", "cmd": "true",
                                                      "done": os.path.join(afile, "s1.DONE")}])
        r = start(cfg_path, plan)
        out = r.stdout + r.stderr
        check(r.returncode == 2 and "not a directory" in out, "done 父目录是个文件：卡上 start 拒：%s" % out.strip())
        check(not os.path.exists(os.path.join(home, "status.json")), "仍然没有看门狗进程")
    print("t5_start_refuses: PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print("t5_start_refuses: FAIL - %s" % e)
        sys.exit(1)
