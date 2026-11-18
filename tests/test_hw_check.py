"""Card check part 1 (hw, read-only, judged per GPU) and part 2 (protocol numbers vs baseline, bad_gpus).
Fake nvidia-smi / dmesg text through the fake GPU file; three cases from the field: ECC N/A, row remapping
pending, a hardware Xid on another card's PCI address."""
import json
import os
import sys
import textwrap

from helpers import make_cfg, run_watchdog, write_plan
from test_intake import Base, Card, jdump

from boobook_watch import intake as IN

Q2 = ("0, GPU-aaaa, 00000000:01:00.0, 550.54, 0, 0\n"
      "1, GPU-bbbb, 00000000:8A:00.0, 550.54, 0, 0\n")
REMAP_OK = textwrap.dedent("""
    GPU 00000000:01:00.0
        Remapped Rows
            Correctable Error                 : 0
            Uncorrectable Error               : 0
            Pending                           : No
            Remapping Failure Occurred        : No
    GPU 00000000:8A:00.0
        Remapped Rows
            Pending                           : No
            Remapping Failure Occurred        : No
""")


def hw_cfg(tmp, query=Q2, remap=REMAP_OK, dmesg="", **intake):
    gpu = os.path.join(tmp, "hw_gpu.json")
    jdump(gpu, {"gpus": [{"index": 0, "uuid": "GPU-aaaa", "driver": "550.54", "util": 0, "mem_mb": 0}],
                "hw": {"query": query, "remap": remap, "dmesg": dmesg}})
    return make_cfg(tmp, gpu={"backend": "fake", "fake_file": gpu}, intake=dict({"enabled": True}, **intake))[0]


class HwParse(Base):
    def test_all_readable_ok(self):
        h = IN.hw_check(hw_cfg(self.tmp))
        self.assertEqual([g["state"] for g in h["gpus"]], ["ok", "ok"])
        self.assertEqual((h["driver"], h["count"]), ("550.54", 2))

    def test_ecc_na_is_unknown_not_bad(self):
        q = Q2.replace(", 0, 0\n", ", [N/A], [N/A]\n")
        h = IN.hw_check(hw_cfg(self.tmp, query=q))
        self.assertEqual([g["state"] for g in h["gpus"]], ["unknown", "unknown"])
        self.assertEqual(IN.hw_bad(h), [])

    def test_ecc_uncorrectable_bad(self):
        q = Q2.replace("00000000:8A:00.0, 550.54, 0, 0", "00000000:8A:00.0, 550.54, 0, 4")
        h = IN.hw_check(hw_cfg(self.tmp, query=q))
        self.assertEqual(IN.hw_bad(h), [1])

    def test_remap_pending_bad_only_that_gpu(self):
        head, tail = REMAP_OK.split("GPU 00000000:8A:00.0")
        rm = head + "GPU 00000000:8A:00.0" + tail.replace(": No", ": Yes", 1)
        h = IN.hw_check(hw_cfg(self.tmp, remap=rm))
        self.assertEqual(IN.hw_bad(h), [1])
        self.assertEqual(h["gpus"][0]["state"], "ok")

    def test_xid_on_other_pci_not_counted_soft_xid_noted(self):
        dm = ("[1.0] NVRM: Xid (PCI:0000:3b:00): 79, pid=1, GPU has fallen off the bus.\n"
              "[2.0] NVRM: Xid (PCI:0000:01:00): 13, pid=2, Graphics Exception\n")
        h = IN.hw_check(hw_cfg(self.tmp, dmesg=dm))
        self.assertEqual(IN.hw_bad(h), [])
        self.assertTrue(any("13" in n for n in h["gpus"][0]["notes"]))

    def test_hw_xid_on_own_pci_bad(self):
        dm = "[1.0] NVRM: Xid (PCI:0000:8a:00): 48, pid=1, DBE\n"
        self.assertEqual(IN.hw_bad(IN.hw_check(hw_cfg(self.tmp, dmesg=dm))), [1])

    def test_dmesg_unreadable_is_unknown(self):
        h = IN.hw_check(hw_cfg(self.tmp, dmesg=None))
        self.assertEqual(h["dmesg"], "unreadable")
        self.assertEqual([g["state"] for g in h["gpus"]], ["unknown", "unknown"])

    def test_no_nvidia_smi_is_error_not_bad(self):
        cfg = make_cfg(self.tmp, intake={"enabled": True})[0]
        cfg["gpu"] = {"backend": "nvidia"}

        def runner(*a, **k):
            raise FileNotFoundError("nvidia-smi")
        h = IN.hw_check(cfg, runner)
        self.assertTrue(h["error"])
        self.assertEqual(IN.hw_bad(h), [])


def hw_card(tmp, query=Q2, remap=REMAP_OK, dmesg="", values=None, **intake):
    card = Card(tmp, intake=dict({"enabled": True, "gpus": [0, 1]}, **intake))
    with open(card.gpu) as f:
        g = json.load(f)
    g["hw"] = {"query": query, "remap": remap, "dmesg": dmesg}
    g["gpus"].append(dict(g["gpus"][0], index=1, uuid="GPU-bbbb"))
    jdump(card.gpu, g)
    if values is not None:          # the readout carries per-GPU numbers
        src = open(card.read).read().replace(
            '"tools_version": "tools-0.3",', '"tools_version": "tools-0.3", "values": json.load(open(%r)),' % values)
        open(card.read, "w").write(src)
    return card


class CardCheck(Base):
    def test_bad_gpu_in_credential_and_refused_for_chains(self):
        q = Q2.replace("00000000:8A:00.0, 550.54, 0, 0", "00000000:8A:00.0, 550.54, 0, 4")
        card = hw_card(self.tmp, query=q)
        plan, rc, out = card.run_intake()
        cred = card.cred()
        self.assertEqual(cred["state"], "pass", out)
        self.assertEqual(cred["bad_gpus"], [1])
        self.assertEqual(cred["hw"]["gpus"][1]["state"], "bad")
        p1, _ = card.ordinary("on_bad", gpus=[1])
        self.assertIn("bad", IN.admission(card.cfg, p1, card.home) or "")
        p0, _ = card.ordinary("on_good", gpus=[0])
        self.assertIsNone(IN.admission(card.cfg, p0, card.home))

    def test_every_protocol_gpu_bad_fails(self):
        q = Q2.replace(", 0, 0\n", ", 1, 1\n")
        card = hw_card(self.tmp, query=q)
        card.run_intake()
        self.assertEqual(card.cred()["state"], "fail")
        self.assertEqual(card.n_calls(), 0)          # the protocol did not run

    def test_intake_gpus_env_excludes_bad(self):
        q = Q2.replace("00000000:01:00.0, 550.54, 0, 0", "00000000:01:00.0, 550.54, 0, 4")
        envf = os.path.join(self.tmp, "gpus_env.txt")
        card = hw_card(self.tmp, query=q)
        cfg = dict(card.cfg)
        cfg["intake"] = dict(cfg["intake"], collect_cmd="echo $BOOBOOK_INTAKE_GPUS > %s && " % envf + cfg["intake"]["collect_cmd"])
        cfg2, path2 = make_cfg(self.tmp, intake=cfg["intake"], gpu=cfg["gpu"])
        run_watchdog(path2, write_plan(self.tmp, IN.make_plan(cfg2, "testbox", IN.new_run_id("testbox"))), timeout=90)
        self.assertEqual(open(envf).read().strip(), "1")

    def test_proto_values_mismatch_marks_gpu_bad(self):
        vals = os.path.join(self.tmp, "vals.json")
        jdump(vals, {"0": {"11": 1.0, "12": 2.0}, "1": {"11": 1.0, "12": 2.5}})
        card = hw_card(self.tmp, values=vals, proto_tol=0.1)
        card.run_intake()
        cred = card.cred()
        self.assertEqual(cred["state"], "pass")
        self.assertEqual(cred["bad_gpus"], [1])
        self.assertTrue(cred["proto"]["compared"])
        # the baseline (GPU 0 of the first run) is kept: next run compares against it
        self.assertTrue(os.path.exists(IN.proto_baseline_path(card.home)))
        jdump(vals, {"0": {"11": 1.5, "12": 2.0}, "1": {"11": 1.0, "12": 2.0}})
        card.run_intake()
        self.assertEqual(card.cred()["bad_gpus"], [0])

    def test_off_by_default_nothing_changes(self):
        card = Card(self.tmp)                       # intake.enabled not set
        self.assertFalse(IN.hw_enabled(card.cfg))
        card.run_intake()
        cred = card.cred()
        self.assertEqual(cred["state"], "pass")
        self.assertNotIn("hw", cred)
        self.assertNotIn("bad_gpus", cred)
