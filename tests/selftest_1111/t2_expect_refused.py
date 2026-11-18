# -*- coding: utf-8 -*-
"""改动 2 · 起链被拒时也往 expect.tsv 登记一行，note 写明原因（「起链被拒：…」）。
拒绝必须发生在发出任何东西之前：runner 一旦被调用就让测试失败（= 没有 ssh / scp）。"""
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout

from common import Temp, check, make_cfg
from boobook_watch import up

SENT = []


def never_run(*a, **kw):
    SENT.append(a)
    raise AssertionError("refused plan must not reach ssh/scp: %r" % (a,))


def no_ssh(*a, **kw):
    """Stand-in for subprocess.run on the happy path: records the call, then fails like a card that is not there."""
    SENT.append(a)
    raise OSError("selftest: no ssh")


def ok_ssh(*a, **kw):
    """Stand-in for subprocess.run: everything (mkdir, scp, remote start) succeeds."""
    SENT.append(a)
    return subprocess.CompletedProcess(a, 0, stdout="", stderr="")


def call(tmp, cfg, plan, host="boxT", runner=never_run):
    SENT.clear()
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        rc = up.main(["--config", os.path.join(tmp, "boobook.json"), host, plan], runner=runner)
    return rc, err.getvalue()


def rows(cfg):
    path = cfg["patrol"]["expect_file"]
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            if ln.strip() and not ln.startswith("#"):
                out.append(dict(zip(cfg["patrol"]["expect_columns"], ln.rstrip("\n").split("\t"))))
    return out


def main():
    with Temp() as tmp:
        cfg, _ = make_cfg(tmp)

        # a) a step with a relative done flag (the classic "chain runs all night, every step red")
        plan = os.path.join(tmp, "rel.json")
        with open(plan, "w", encoding="utf-8") as f:
            f.write('{"chain": "st_refused_rel", "owner": "selftest", "plan_end": "23:59", "gpus": [],'
                    ' "steps": [{"name": "s1", "cmd": "true", "done": "out/s1.DONE"}]}')
        rc, err = call(tmp, cfg, plan)
        check(rc == 2, "相对 done 的链被拒（rc 2）")
        check(not SENT, "被拒之后没有 ssh / scp 发出")
        rs = [r for r in rows(cfg) if r["chain"] == "st_refused_rel"]
        check(len(rs) == 1, "expect.tsv 里多了一行登记（共 %d 行）" % len(rs))
        check(rs[0]["note"].startswith("[refused]"), "note 以「起链被拒：」开头：%s" % rs[0]["note"])
        check("第 1 步" in rs[0]["note"], "note 说清是第 1 步：%s" % rs[0]["note"])
        check("绝对路径" in rs[0]["note"], "note 说清原因是相对路径：%s" % rs[0]["note"])
        check("⛔" in err, "stderr 也说了原因：%s" % err.strip().splitlines()[0])

        # b) no owner
        plan = os.path.join(tmp, "noowner.json")
        with open(plan, "w", encoding="utf-8") as f:
            f.write('{"chain": "st_refused_owner", "plan_end": "23:59", "gpus": [],'
                    ' "steps": [{"name": "s1", "cmd": "true", "done": "%s/s1.DONE"}]}' % tmp)
        rc, err = call(tmp, cfg, plan)
        check(rc == 2 and not SENT, "没写 owner 的链被拒，且没发出任何东西")
        rs = [r for r in rows(cfg) if r["chain"] == "st_refused_owner"]
        check(len(rs) == 1 and "owner" in rs[0]["note"], "note 写明缺 owner：%s" % (rs[0]["note"] if rs else "-"))

        # c) two refusals of the same chain in a row: one row, no duplicate
        rc, _ = call(tmp, cfg, plan)
        n = len([r for r in rows(cfg) if r["chain"] == "st_refused_owner"])
        check(rc == 2 and n == 1, "同一条链再拒一次不重复登记（%d 行）" % n)

        # d) a good plan still registers the normal row (note boobook-up …)
        plan = os.path.join(tmp, "good.json")
        with open(plan, "w", encoding="utf-8") as f:
            f.write('{"chain": "st_good", "owner": "selftest", "plan_end": "23:59", "gpus": [],'
                    ' "steps": [{"name": "s1", "cmd": "true", "done": "%s/s1.DONE"}]}' % tmp)
        rc, err = call(tmp, cfg, plan, runner=no_ssh)   # reaches the runner, which fails like an unreachable card
        rs = [r for r in rows(cfg) if r["chain"] == "st_good"]
        check(len(rs) == 1 and rs[0]["note"].startswith("boobook up"), "合规矩的计划先登记正常行：%s" % (rs[0] if rs else "-"))
        check(rc == 2 and SENT, "合法的计划才会走到 ssh/scp（这里 ssh 故意失败）")

        # e) the same chain is refused, then fixed and started: the row is corrected in place, not duplicated,
        #    and no other row is touched
        plan_bad = os.path.join(tmp, "later_bad.json")
        with open(plan_bad, "w", encoding="utf-8") as f:
            f.write('{"chain": "st_later", "owner": "selftest", "plan_end": "23:59", "gpus": [],'
                    ' "steps": [{"name": "s1", "cmd": "true", "done": "out/s1.DONE"}]}')
        rc, _ = call(tmp, cfg, plan_bad)
        before = [dict(r) for r in rows(cfg)]
        check(rc == 2 and [r for r in before if r["chain"] == "st_later"][0]["note"].startswith("[refused]"),
              "先被拒：expect 里是一行「起链被拒」")
        plan_ok = os.path.join(tmp, "later_ok.json")
        with open(plan_ok, "w", encoding="utf-8") as f:
            f.write('{"chain": "st_later", "owner": "selftest2", "plan_end": "23:59", "gpus": [],'
                    ' "steps": [{"name": "s1", "cmd": "true", "done": "%s/s1.DONE"}]}' % tmp)
        rc, out = call(tmp, cfg, plan_ok, runner=ok_ssh)
        after = [dict(r) for r in rows(cfg)]
        later = [r for r in after if r["chain"] == "st_later"]
        check(rc == 0, "改好之后起链成功（rc 0）")
        check(len(later) == 1, "仍然只有一行（%d 行）" % len(later))
        check(not later[0]["note"].startswith("[refused]"), "note 不再是被拒：%s" % later[0]["note"])
        check("已更正" in later[0]["note"], "note 写明此前的拒绝已更正：%s" % later[0]["note"])
        check(later[0]["owner"] == "selftest2", "owner 跟着新计划更正了：%s" % later[0]["owner"])
        check(later[0]["plan_end"], "plan_end 也写上了：%s" % later[0]["plan_end"])
        others = [r for r in before if r["chain"] != "st_later"]
        check(all(r in after for r in others), "别的行（%d 行）一个字没动" % len(others))
    print("t2_expect_refused: PASS")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        print("t2_expect_refused: FAIL - %s" % e)
        sys.exit(1)
