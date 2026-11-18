#!/usr/bin/env python3
"""Demo GPU load for trying boobook-watch on one computer (needs PyTorch with CUDA).

  python3 gpu_load.py GB SECONDS [--idle] [--ignore-term]

Holds about GB of GPU memory for SECONDS (0 = until killed); busy matrix products unless --idle.
--ignore-term ignores SIGTERM, so the leftover sweep has to use SIGKILL."""
import signal
import sys
import time

import torch

gb, secs = float(sys.argv[1]), float(sys.argv[2])
idle = "--idle" in sys.argv
if "--ignore-term" in sys.argv:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
hold = torch.empty(int(gb * (1 << 30)) // 4, dtype=torch.float32, device="cuda")
a = torch.randn(2048, 2048, device="cuda")
print("gpu_load: holding %.1f GB, idle=%s" % (gb, idle), flush=True)
t0 = time.time()
while secs <= 0 or time.time() - t0 < secs:
    if idle:
        time.sleep(1)
    else:
        for _ in range(20):
            a = (a @ a).tanh()
        torch.cuda.synchronize()
        time.sleep(0.05)
print("gpu_load: done after %.0f s" % (time.time() - t0), flush=True)
