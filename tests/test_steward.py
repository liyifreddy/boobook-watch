"""Optional agent steward: off = patrol unchanged; on = one agent per round, whitelist-only actions,
per-hour cap, no overlapping rounds, every round archived."""
import fcntl
import json
import os
import sys
import tempfile
import unittest

from helpers import make_cfg
from boobook_watch import patrol as PT
from boobook_watch import steward as S

AGENT = r'''
import sys
p = open(sys.argv[1], encoding="utf-8").read()
print("saw board" if "steward round" in p else "no board")
print("saw guide" if "GUIDE-MARKER" in p else "no guide")
for line in open(sys.argv[2], encoding="utf-8"):
    print(line.rstrip("\n"))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.agent = os.path.join(self.tmp, "agent.py")
        with open(self.agent, "w") as f:
            f.write(AGENT)
        self.say = os.path.join(self.tmp, "say.txt")
        self.write_say("all fine")
        self.guide = os.path.join(self.tmp, "guide.md")
        with open(self.guide, "w") as f:
            f.write("GUIDE-MARKER\n")
        self.marks = os.path.join(self.tmp, "marks")

    def write_say(self, text):
        with open(self.say, "w") as f:
            f.write(text + "\n")

    def cfg(self, **st):
        base = {"enabled": True, "detach": False, "guide": self.guide,
                "cmd": "%s %s {prompt_file} %s" % (sys.executable, self.agent, self.say),
                "actions": {"restart": {"cmd": "echo {chain} >> " + self.marks, "help": "restart a chain"}}}
        base.update(st)
        cfg, _ = make_cfg(self.tmp, steward=base)
        return cfg

    def sd(self, cfg):
        return S.out_dir(cfg)

    def journal(self, cfg):
        with open(os.path.join(self.sd(cfg), "steward.md"), encoding="utf-8") as f:
            return f.read()

    def marks_lines(self):
        if not os.path.exists(self.marks):
            return []
        with open(self.marks) as f:
            return f.read().split()


class Off(Base):
    def test_off_patrol_unchanged(self):
        cfg, _ = make_cfg(self.tmp)
        self.assertFalse(cfg["steward"]["enabled"])
        PT.run_round(cfg, hosts=[])
        self.assertFalse(os.path.exists(os.path.join(cfg["patrol"]["out_dir"], "steward")))
        self.assertTrue(os.path.exists(os.path.join(cfg["patrol"]["out_dir"], "board.md")))


class On(Base):
    def test_round_after_patrol_archives(self):
        cfg = self.cfg()
        PT.run_round(cfg, hosts=[])
        j = self.journal(cfg)
        self.assertIn("saw board", j)
        self.assertIn("saw guide", j)
        rounds = os.listdir(os.path.join(self.sd(cfg), "rounds"))
        self.assertEqual(len(rounds), 1)
        rd = os.path.join(self.sd(cfg), "rounds", rounds[0])
        for f in ("prompt.txt", "agent_out.txt"):
            self.assertTrue(os.path.exists(os.path.join(rd, f)), f)
        self.assertTrue(os.path.exists(os.path.join(self.sd(cfg), "HEARTBEAT")))

    def test_whitelisted_action_runs_once_per_hour(self):
        cfg = self.cfg()
        self.write_say("chain c1 died\nACTION: restart chain=c1")
        self.assertEqual(S.run_once(cfg), 0)
        self.assertEqual(self.marks_lines(), ["c1"])
        S.run_once(cfg)
        self.assertEqual(self.marks_lines(), ["c1"], "second request within the hour is refused")
        self.assertIn("action_max_per_hour", self.journal(cfg))

    def test_refusals(self):
        cfg = self.cfg()
        self.write_say("ACTION: rm_rf path=/\nACTION: restart chain=c1;reboot\nACTION: restart host=x\nACTION: restart")
        S.run_once(cfg)
        self.assertEqual(self.marks_lines(), [])
        with open(os.path.join(self.sd(cfg), "actions.jsonl")) as f:
            recs = [json.loads(line) for line in f]
        self.assertEqual([r["refused"] for r in recs], ["not_whitelisted", "bad_arg", "args_mismatch", "args_mismatch"])
        self.assertFalse(any(r["ran"] for r in recs))

    def test_skip_when_previous_round_runs(self):
        cfg = self.cfg()
        os.makedirs(self.sd(cfg), exist_ok=True)
        with open(os.path.join(self.sd(cfg), "round.lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(S.run_once(cfg), S.SKIPPED)
        self.assertIn("round.lock", self.journal(cfg))
        self.assertEqual(os.listdir(os.path.join(self.sd(cfg), "rounds")), [])

    def test_silent_agent(self):
        cfg = self.cfg(cmd="true")
        self.assertEqual(S.run_once(cfg), 1)
        self.assertIn("wrote nothing", self.journal(cfg))

    def test_timeout(self):
        cfg = self.cfg(cmd="sleep 5", timeout_s=1)
        self.assertEqual(S.run_once(cfg), 1)

    def test_zh(self):
        cfg = self.cfg(cmd="true")
        cfg["lang"] = "zh"
        S.run_once(cfg)
        self.assertIn("值守第 1 轮", self.journal(cfg))


if __name__ == "__main__":
    unittest.main()
