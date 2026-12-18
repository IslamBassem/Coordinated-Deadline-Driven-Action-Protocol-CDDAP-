#!/usr/bin/env python3
"""Cross-platform baseline: 1 Master + 4 Executors with distinct clock skews."""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKEWS = {1: -35.0, 2: 20.0, 3: -15.0, 4: 45.0}


def main() -> int:
    log_dir = os.path.join(HERE, "logs")
    server = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"),
                               "--log-dir", log_dir, "--accept-ms", "5",
                               "--csv-out", os.path.join(log_dir, "baseline.csv")])
    time.sleep(0.5)
    clients = [subprocess.Popen([sys.executable, os.path.join(HERE, "client.py"),
                                 "--client-id", str(cid), "--skew-ms", str(skew),
                                 "--log-dir", log_dir]) for cid, skew in SKEWS.items()]
    try:
        status = server.wait(timeout=90)
        for c in clients:
            c.wait(timeout=15)
    finally:
        for proc in [server, *clients]:
            if proc.poll() is None:
                proc.terminate()
    print(f"\nBASELINE {'PASS' if status == 0 else 'FAIL'} "
          f"(TRUE divergence <= 5 ms, 0 deadline misses). Logs: {log_dir}")
    return status


if __name__ == "__main__":
    sys.exit(main())
