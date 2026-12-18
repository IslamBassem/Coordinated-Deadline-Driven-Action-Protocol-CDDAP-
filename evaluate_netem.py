#!/usr/bin/env python3
"""Automated CDDAP evaluation: tc netem (Linux, root) or the userspace relay.

  sudo python3 evaluate_netem.py                      # real tc netem
  python3 evaluate_netem.py --simulate-only           # no root, any OS
  python3 evaluate_netem.py --dry-run                 # print the plan only
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
SKEWS = {1: -35.0, 2: 20.0, 3: -15.0, 4: 45.0}
LEAD_MS = 500


def scenario(netem: str, delay=0, jitter=0, loss=0, corr=0, limit: Optional[float] = None):
    return {"netem": netem, "delay": delay, "jitter": jitter, "loss": loss, "corr": corr,
            "limit": limit}


SCENARIOS = {
    "baseline": scenario("", limit=5.0),
    "symmetric_delay": scenario("delay 50ms", delay=50, limit=15.0),
    "high_jitter": scenario("delay 40ms 20ms distribution normal", delay=40, jitter=20, limit=25.0),
    "bursty_loss": scenario("loss 5% 10%", loss=5, corr=10),
    # Supplementary: one-way delay ~ lead time, to exercise the late-drop path.
    "late_drop_stress": scenario("delay 500ms 40ms distribution normal", delay=500, jitter=40),
}
RAW_FIELDS = ["scenario", "backend", "run", "seed", "window", "action_id", "expected", "executed",
              "deadline_miss_count", "command_lost", "confirm_lost", "expired_executions",
              "execution_divergence_ms", "self_reported_divergence_ms",
              "calculated_clock_offset_us", "clock_offset_error_us", "max_fire_error_ms",
              "rtt_variance_ms", "rtt_stddev_ms"]
METRICS = ["execution_divergence_ms", "self_reported_divergence_ms", "calculated_clock_offset_us",
           "clock_offset_error_us", "deadline_miss_count", "rtt_variance_ms", "rtt_stddev_ms"]
PER_RUN = {"deadline_miss_count", "rtt_variance_ms", "rtt_stddev_ms"}


def read_csv(path: str) -> List[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path: str, rows: List[dict], fields: Optional[List[str]] = None) -> None:
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def tc(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["tc", "qdisc", *args], check=check, capture_output=True, text=True)


class Netem:
    """Adds a root netem qdisc and removes it on exit (only if we added it)."""

    def __init__(self, iface: str, spec: str, seed: int) -> None:
        self.iface, self.spec, self.seed, self.active = iface, spec, seed, False

    def __enter__(self) -> "Netem":
        if self.spec:
            base = ["add", "dev", self.iface, "root", "netem", *self.spec.split()]
            try:
                tc(*base, "seed", str(self.seed))          # iproute2 >= 6.5
            except subprocess.CalledProcessError:
                tc(*base)
            self.active = True
        return self

    def change(self, spec: str) -> None:
        tc("replace", "dev", self.iface, "root", "netem", *spec.split())
        self.active = True

    def __exit__(self, *_: object) -> None:
        if self.active:
            tc("del", "dev", self.iface, "root", check=False)


def netem_available(iface: str) -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("tc"):
        return False
    try:
        tc("add", "dev", iface, "root", "netem", "delay", "1ms")
    except subprocess.CalledProcessError:
        return False
    tc("del", "dev", iface, "root", check=False)
    return True


def run_once(args, name: str, run: int, run_dir: str, actions: int, profile: Optional[str] = None,
             pcap: bool = False) -> None:
    """Start capture, relay (if simulating), 1 Master and 4 Executors; wait for them."""
    sc, seed = SCENARIOS[name], args.seed + run
    os.makedirs(run_dir, exist_ok=True)
    server_port, proxy_port = args.port, args.port + 100
    client_port = proxy_port if args.simulate_only else server_port
    py, procs = sys.executable, []
    try:
        if pcap and shutil.which("tcpdump"):
            flt = f"udp port {server_port} or udp port {proxy_port}"
            dump = subprocess.Popen(["tcpdump", "-i", args.iface, "-U", "-Z", "root", "-w",
                                     os.path.join(args.out, "pcap", f"{name}.pcap"), flt],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(dump)
            time.sleep(0.5)
        if args.simulate_only:
            cmd = [py, os.path.join(HERE, "netem_proxy.py"), "--listen-port", str(proxy_port),
                   "--server-port", str(server_port), "--delay-ms", str(sc["delay"]),
                   "--jitter-ms", str(sc["jitter"]), "--loss-pct", str(sc["loss"]),
                   "--loss-corr-pct", str(sc["corr"]), "--seed", str(seed)]
            if profile:
                cmd += ["--profile", profile]
            procs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL))
            time.sleep(0.2)
        server = subprocess.Popen(
            [py, os.path.join(HERE, "server.py"), "--port", str(server_port), "--actions",
             str(actions), "--lead-ms", str(LEAD_MS), "--log-dir", run_dir,
             "--accept-ms", str(sc["limit"] or 25), "--sync-samples", str(args.window),
             "--csv-out", os.path.join(run_dir, "server_actions.csv")], stdout=subprocess.DEVNULL)
        procs.append(server)
        time.sleep(0.3)
        clients = [subprocess.Popen(
            [py, os.path.join(HERE, "client.py"), "--client-id", str(cid), "--skew-ms", str(skew),
             "--server-port", str(client_port), "--window", str(args.window),
             "--log-dir", run_dir], stdout=subprocess.DEVNULL) for cid, skew in SKEWS.items()]
        procs += clients
        server.wait(timeout=120)
        for c in clients:
            c.wait(timeout=30)
        if server.returncode == 2:
            raise RuntimeError(f"{name} run {run}: clients never synchronized")
    finally:
        time.sleep(0.2)
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


def collect(args, name: str, run: int, run_dir: str):
    """Merge server and client CSVs. Client event files are the ground truth."""
    backend = "userspace_relay" if args.simulate_only else "tc_netem"
    server_rows = read_csv(os.path.join(run_dir, "server_actions.csv"))
    events: Dict[int, Dict[int, dict]] = {}
    sync_rows, rtts = [], []
    for cid in SKEWS:
        for ev in read_csv(os.path.join(run_dir, f"client_{cid}_events.csv")):
            events.setdefault(int(ev["action_id"]), {})[cid] = ev
        for s in read_csv(os.path.join(run_dir, f"client_{cid}_sync.csv")):
            rtts.append(int(s["rtt_us"]) / 1000.0)
            sync_rows.append({"scenario": name, "run": run, "client_id": cid,
                              "skew_ms": SKEWS[cid], "window": args.window, **s})
    variance = statistics.pvariance(rtts) if len(rtts) > 1 else 0.0

    def spread(values: List[int]):
        return round((max(values) - min(values)) / 1000.0, 3) if len(values) > 1 else ""

    rows, event_rows = [], []
    for srv in server_rows:
        aid, t_target = int(srv["action_id"]), int(srv["t_target_us"])
        got = events.get(aid, {})
        done = {c: e for c, e in got.items() if e["status"] == "EXECUTED"}
        late = len(got) - len(done)
        confirmed = int(srv["executed"]) + int(srv["deadline_miss_count"])
        theta = [int(e["theta_bar_us"]) for e in got.values()]
        errors = [abs(int(e["theta_bar_us"]) + SKEWS[c] * 1000) for c, e in got.items()]
        rows.append({
            "scenario": name, "backend": backend, "run": run, "seed": args.seed + run,
            "window": args.window, "action_id": aid, "expected": len(SKEWS),
            "executed": len(done), "deadline_miss_count": late,
            "command_lost": len(SKEWS) - len(got), "confirm_lost": max(len(got) - confirmed, 0),
            # ground truth: the command physically arrived after T_target yet still ran
            "expired_executions": sum(int(e["arrival_true_us"]) > t_target for e in done.values()),
            "execution_divergence_ms": spread([int(e["t_true_exec_us"]) for e in done.values()]),
            "self_reported_divergence_ms": spread([int(e["t_exec_us"]) for e in done.values()]),
            "calculated_clock_offset_us": round(statistics.median(theta)) if theta else "",
            "clock_offset_error_us": round(statistics.fmean(errors)) if errors else "",
            "max_fire_error_ms": round(max(abs(int(e["t_true_exec_us"]) - t_target)
                                           for e in done.values()) / 1000, 3) if done else "",
            "rtt_variance_ms": round(variance, 4), "rtt_stddev_ms": round(math.sqrt(variance), 4)})
    for aid, per_client in events.items():
        for cid, ev in per_client.items():
            event_rows.append({"scenario": name, "run": run, "client_id": cid, **ev})
    return rows, sync_rows, event_rows


def summarize(raw: List[dict]) -> List[dict]:
    out = []
    for name in SCENARIOS:
        rows = [r for r in raw if r["scenario"] == name]
        if not rows:
            continue
        runs = sorted({r["run"] for r in rows}, key=int)
        for metric in METRICS:
            if metric == "deadline_miss_count":
                values = [sum(int(r[metric]) for r in rows if r["run"] == k) for k in runs]
            elif metric in PER_RUN:
                values = [float(next(r[metric] for r in rows if r["run"] == k)) for k in runs]
            else:
                values = [float(r[metric]) for r in rows if r[metric] != ""]
            if not values:
                continue
            limit = SCENARIOS[name]["limit"]
            verdict = ""
            if metric == "execution_divergence_ms" and limit:
                verdict = "PASS" if max(values) <= limit else "FAIL"
            if metric == "deadline_miss_count" and name == "baseline":
                verdict = "PASS" if max(values) == 0 else "FAIL"
            if metric == "deadline_miss_count" and name == "bursty_loss":
                verdict = "PASS" if not sum(int(r["expired_executions"]) for r in rows) else "FAIL"
            out.append({"scenario": name, "backend": rows[0]["backend"], "metric": metric,
                        "min": round(min(values), 4), "median": round(statistics.median(values), 4),
                        "max": round(max(values), 4), "n_runs": len(runs), "n_actions": len(rows),
                        "verdict": verdict})
    return out


def convergence_demo(args) -> None:
    """One run with a clean -> jitter -> clean profile, to show cadence switching."""
    run_dir = os.path.join(args.out, "runs", "convergence_demo")
    if args.simulate_only:
        run_once(args, "baseline", 0, run_dir, 15, profile="0:0:0,4:40:20,8:0:0")
    else:
        with Netem(args.iface, "", args.seed) as netem:
            timers = [threading.Timer(4, netem.change, ("delay 40ms 20ms distribution normal",)),
                      threading.Timer(8, netem.change, ("delay 0ms",))]
            for t in timers:
                t.start()
            try:
                run_once(args, "baseline", 0, run_dir, 15)
            finally:
                for t in timers:
                    t.cancel()
    _, sync_rows, _ = collect(args, "convergence_demo", 0, run_dir)
    write_csv(os.path.join(args.out, "convergence_sync.csv"), sync_rows)
    print("[EVAL] convergence demo written")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--iface", default="lo")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--actions", type=int, default=10)
    p.add_argument("--window", type=int, default=5)
    p.add_argument("--seed", type=int, default=5400)
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--out", default=os.path.join(HERE, "results"))
    p.add_argument("--scenarios", nargs="+", choices=list(SCENARIOS), default=list(SCENARIOS))
    p.add_argument("--no-pcap", action="store_true")
    p.add_argument("--convergence-demo", action="store_true")
    p.add_argument("--simulate-only", action="store_true", help="use netem_proxy.py, not tc")
    p.add_argument("--dry-run", action="store_true", help="print the plan, run nothing")
    args = p.parse_args()

    if args.dry_run:
        for name in args.scenarios:
            spec = SCENARIOS[name]["netem"]
            print(f"# {name}: {args.runs} runs x {args.actions} actions, seeds "
                  f"{args.seed + 1}..{args.seed + args.runs}")
            if spec:
                print(f"tc qdisc add dev {args.iface} root netem {spec}")
                print(f"tc qdisc del dev {args.iface} root")
        return 0
    if not args.simulate_only and not netem_available(args.iface):
        print("tc netem is unavailable (needs Linux, root and the sch_netem module).\n"
              "Re-run with sudo, or use --simulate-only.", file=sys.stderr)
        return 2

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)            # so finally blocks remove tc rules
    os.makedirs(os.path.join(args.out, "pcap"), exist_ok=True)
    if args.convergence_demo:
        convergence_demo(args)
        return 0

    paths = {k: os.path.join(args.out, f"{k}.csv")
             for k in ("raw_metrics", "sync_timeseries", "events", "summary_stats")}
    keep = {k: [r for r in read_csv(paths[k]) if r["scenario"] not in args.scenarios]
            for k in ("raw_metrics", "sync_timeseries", "events")}
    for name in args.scenarios:
        for run in range(1, args.runs + 1):
            run_dir = os.path.join(args.out, "runs", f"{name}_w{args.window}_run{run}")
            netem_spec = "" if args.simulate_only else SCENARIOS[name]["netem"]
            with Netem(args.iface, netem_spec, args.seed + run):
                run_once(args, name, run, run_dir, args.actions,
                         pcap=run == 1 and not args.no_pcap)
            rows, sync_rows, event_rows = collect(args, name, run, run_dir)
            keep["raw_metrics"] += rows
            keep["sync_timeseries"] += sync_rows
            keep["events"] += event_rows
            div = [r["execution_divergence_ms"] for r in rows if r["execution_divergence_ms"] != ""]
            print(f"[EVAL] {name:<17} run {run}: worst divergence "
                  f"{max(div, default=float('nan')):.3f} ms, late "
                  f"{sum(r['deadline_miss_count'] for r in rows)}, lost "
                  f"{sum(r['command_lost'] for r in rows)}", flush=True)
            write_csv(paths["raw_metrics"], keep["raw_metrics"], RAW_FIELDS)
            write_csv(paths["sync_timeseries"], keep["sync_timeseries"])
            write_csv(paths["events"], keep["events"])
    write_csv(paths["summary_stats"], summarize([{k: str(v) for k, v in r.items()}
                                                 for r in keep["raw_metrics"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
