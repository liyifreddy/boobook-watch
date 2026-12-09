"""Shared test helpers. Every test starts from examples/boobook.example.json and only overrides
what a test needs (temporary directories, fast ticks, a fake GPU), so the shipped example config
is what gets tested."""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
EXAMPLE = os.path.join(ROOT, "examples", "boobook.example.json")

from boobook_watch import config as C  # noqa: E402


def make_cfg(tmp, **over):
    """Write a test config next to tmp (example values + overrides) and return (cfg, path)."""
    with open(EXAMPLE, encoding="utf-8") as f:
        raw = json.load(f)
    gpu_file = os.path.join(tmp, "fake_gpu.json")
    base = {
        "watch_home": os.path.join(tmp, "watch"),
        "gpu": {"backend": "fake", "fake_file": gpu_file},
        "disks": {tmp: 1},
        "watchdog": {"tick_s": 0.1, "kill_grace_s": 1, "cpu_sample_s": 0},
        "patrol": {"hosts_file": os.path.join(ROOT, "examples", "hosts.example.tsv"),
                   "expect_file": os.path.join(ROOT, "examples", "expect.example.tsv"),
                   "out_dir": os.path.join(tmp, "patrol_out"), "cpu_sample_s": 0},
    }
    C._merge(raw, base)
    raw["disks"] = base["disks"]     # replace, not merge: an example disk missing on the test machine (/data) now blocks
    C._merge(raw, over)
    if "disks" in over:
        raw["disks"] = over["disks"]
    path = os.path.join(tmp, "boobook.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False)
    if not os.path.exists(gpu_file):
        set_gpu(tmp, mem=0, util=0)
    return C.load(path), path


def set_gpu(tmp, mem=0, util=0, apps=()):
    p = os.path.join(tmp, "fake_gpu.json")
    with open(p + ".tmp", "w") as f:
        json.dump({"gpus": [{"index": 0, "util": util, "mem_mb": mem, "mem_total_mb": 24000}], "apps": list(apps)}, f)
    os.replace(p + ".tmp", p)


def write_plan(tmp, plan):
    p = os.path.join(tmp, "plan_%s.json" % plan["chain"])
    with open(p, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False)
    return p


def start_watchdog(cfg_path, plan_path):
    env = dict(os.environ, PYTHONPATH=ROOT)
    return subprocess.Popen([sys.executable, "-m", "boobook_watch.watchdog", "--config", cfg_path, "run", plan_path],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def run_watchdog(cfg_path, plan_path, timeout=60):
    p = start_watchdog(cfg_path, plan_path)
    out, _ = p.communicate(timeout=timeout)
    return p.returncode, out.decode("utf-8", "replace")


def wait_for(pred, timeout=20, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def chain_dir(cfg, chain):
    return os.path.join(cfg["watch_home"], chain)


def events(cfg, chain):
    out = []
    with open(os.path.join(chain_dir(cfg, chain), "events.log"), encoding="utf-8") as f:
        for ln in f:
            if "\t" in ln:
                out.append(json.loads(ln.rsplit("\t", 1)[1]))
    return out


def status(cfg, chain):
    with open(os.path.join(chain_dir(cfg, chain), "status.json"), encoding="utf-8") as f:
        return json.load(f)


def tmpdir():
    return tempfile.mkdtemp(prefix="boobook_test_")


def packed(kw):
    """The files `boobook up` sent in its one packed ssh: {arcname: bytes} (empty when this call sent nothing)."""
    import io as _io
    import tarfile as _tar
    data = kw.get("input")
    if not data:
        return {}
    with _tar.open(fileobj=_io.BytesIO(data), mode="r:gz") as tf:
        return {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
