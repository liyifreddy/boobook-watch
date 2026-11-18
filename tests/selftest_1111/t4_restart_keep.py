# -*- coding: utf-8 -*-
"""改动 4 · 重起时上一轮的 CHAIN_FAIL / ALL_DONE 改名保留（不删），状态记进 status.json 的 last_end_state。"""
import glob
import os

from common import Temp, check, home_of, make_cfg, read_json, run_watchdog, write_plan


def main():
    with Temp() as tmp:
        cfg, cfg_path = make_cfg(tmp)
        done = os.path.join(tmp, "s1.DONE")
        plan = write_plan(tmp, "st_keep", [{"name": "s1", "cmd": "exit 1", "done": done}])
        home = home_of(cfg, "st_keep")

        # 第一轮：注定失败 -> CHAIN_FAIL
        r = run_watchdog(cfg_path, plan)
        fail = os.path.join(home, "CHAIN_FAIL")
        check(r.returncode == 0 and os.path.exists(fail), "第一轮跑成 CHAIN_FAIL")
        check(read_json(os.path.join(home, "status.json"))["state_code"] == "done_with_failures", "status.json 记 done_with_failures")
        original = open(fail, encoding="utf-8").read()

        # 第二轮：done 已在 -> 这步跳过 -> ALL_DONE；上一轮的 CHAIN_FAIL 必须还在（改名）
        open(done, "w").write("x\n")
        r = run_watchdog(cfg_path, plan)
        st = read_json(os.path.join(home, "status.json"))
        kept = sorted(glob.glob(fail + ".keep_*"))
        check(r.returncode == 0, "第二轮跑完退出码 0")
        check(len(kept) == 1, "上一轮的 CHAIN_FAIL 改名保留成一份（%s）" % [os.path.basename(k) for k in kept])
        check(open(kept[0], encoding="utf-8").read() == original, "保留的那份内容与上一轮 CHAIN_FAIL 一致")
        check(not os.path.exists(fail), "CHAIN_FAIL 不再占着原位（已被改名挪开）")
        check(os.path.exists(os.path.join(home, "ALL_DONE")), "第二轮写了自己的 ALL_DONE")
        check(st["last_end_state"] == "done_with_failures", "status.json 记住上一轮是 done_with_failures：%r" % st["last_end_state"])
        check(st.get("last_end_marker", "").startswith("CHAIN_FAIL.keep_"), "还记下保留的文件名：%r" % st.get("last_end_marker"))
        ev = open(os.path.join(home, "events.log"), encoding="utf-8").read()
        check("改名保留" in ev, "events.log 有一行说改名保留了 CHAIN_FAIL")

        # 第三轮：上一轮是 ALL_DONE，同样要保留
        r = run_watchdog(cfg_path, plan)
        st = read_json(os.path.join(home, "status.json"))
        kept_all = sorted(glob.glob(os.path.join(home, "ALL_DONE.keep_*")))
        check(len(kept_all) == 1, "上一轮的 ALL_DONE 也改名保留成一份")
        check(st["last_end_state"] == "done", "记住上一轮是 done：%r" % st["last_end_state"])

        # 反复重起不覆盖：第 1 份 CHAIN_FAIL 还在
        check(open(kept[0], encoding="utf-8").read() == original, "多次重起后最早那份 CHAIN_FAIL 仍原样在")
    print("t4_restart_keep: PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print("t4_restart_keep: FAIL - %s" % e)
        raise SystemExit(1)
