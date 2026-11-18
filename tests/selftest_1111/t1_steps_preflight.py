# -*- coding: utf-8 -*-
"""改动 1 · 起链预检：每步 name / cmd / done 三项齐、done 是绝对路径、done 父目录可写；不满足就拒并说清哪一步。"""
import os
import stat
import sys

from common import Temp, check, make_cfg
from boobook_watch import i18n
from boobook_watch.watchdog import steps_preflight

FAILS = []


def why(plan, cfg):
    return steps_preflight(plan, cfg)


def main():
    with Temp() as tmp:
        cfg, _ = make_cfg(tmp)
        base = os.path.join(tmp, "out")
        os.makedirs(base)

        good = {"chain": "t", "steps": [
            {"name": "s1", "cmd": "true", "done": os.path.join(base, "s1.DONE")},
            {"name": "s2", "cmd": "true", "done": os.path.join(base, "deep", "s2.DONE")}]}   # deep/ will be made by the step
        check(steps_preflight(good, cfg, check_done_dir=True) is None,
              "三键齐、done 绝对路径、父目录可写 -> 放行（含尚未创建的子目录，判最近的已存在父目录）")

        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true", "done": os.path.join(base, "s1.DONE")},
                                     {"name": "s2", "done": os.path.join(base, "s2.DONE")}]}
        w = why(p, cfg)
        check(w and "第 2 步" in w and "cmd" in w, "缺 cmd -> 拒，且指出第 2 步缺 cmd：%s" % w)

        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true"}]}
        w = why(p, cfg)
        check(w and "第 1 步" in w and "done" in w, "缺 done -> 拒，指出第 1 步：%s" % w)

        p = {"chain": "t", "steps": [{"cmd": "true", "done": os.path.join(base, "x.DONE")}]}
        w = why(p, cfg)
        check(w and "第 1 步" in w and "name" in w, "缺 name -> 拒，指出第 1 步：%s" % w)

        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true", "done": "out/s1.DONE"}]}
        w = why(p, cfg)
        check(w and "不是绝对路径" in w, "done 相对路径 -> 拒：%s" % w)

        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true", "done": "~/x/s1.DONE"}]}
        w = why(p, cfg)
        check(w and "不是绝对路径" in w, "done 用 ~ -> 拒（看门狗不展开它）：%s" % w)

        # a plan whose done flags live on the card: accepted locally (these paths cannot be judged here) …
        card = {"chain": "t", "steps": [
            {"name": "s1", "cmd": "true", "done": "/data/runs/out/s1.DONE"},
            {"name": "s2", "cmd": "true", "done": "/data/runs/out/s2.DONE"}]}
        check(why(card, cfg) is None, "卡上路径（/root/…）三键齐、绝对路径 -> 本机起链放行，不查父目录")

        # … and judged only where the paths are real (start on the card)
        afile = os.path.join(tmp, "afile")
        open(afile, "w").write("x")
        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true", "done": os.path.join(afile, "s1.DONE")}]}
        check(why(p, cfg) is None, "本机起链不查 done 父目录（同一个计划）")
        w = steps_preflight(p, cfg, check_done_dir=True)
        check(w and "not a directory" in w, "卡上 start 才查：父路径是个文件 -> 拒：%s" % w)

        ro = os.path.join(tmp, "ro")
        os.makedirs(ro)
        os.chmod(ro, stat.S_IRUSR | stat.S_IXUSR)
        p = {"chain": "t", "steps": [{"name": "s1", "cmd": "true", "done": os.path.join(ro, "s1.DONE")}]}
        w = steps_preflight(p, cfg, check_done_dir=True)
        if os.access(ro, os.W_OK):      # running as root: permissions say nothing, tell it like it is
            print("  skip - 卡上 start 查父目录只读一项（当前身份是 root，写权限恒为真）")
        else:
            check(w and "写不进" in w, "done 父目录不可写 -> 拒：%s" % w)

        p = {"chain": "t", "steps": []}
        check(why(p, cfg) is not None, "steps 为空 -> 拒")
        p = {"chain": "t"}
        check(why(p, cfg) is not None, "没有 steps -> 拒")

        # the refusal text reaches the operator in the plan's language
        zh = i18n.t(cfg, "pf_step_done_abs", i=3, name="s3", done="a.DONE")
        check("第 3 步" in zh and "绝对路径" in zh, "中文拒绝文本带步号：%s" % zh)
    print("t1_steps_preflight: PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print("t1_steps_preflight: FAIL - %s" % e)
        sys.exit(1)
