#!/usr/bin/env python3
"""CDDAP Master Node: time authority, action dispatcher and telemetry collector.

Exit status: 0 = every action passed, 1 = at least one failed, 2 = never started.
"""
from __future__ import annotations

import argparse
import csv
import os
import socket
import struct
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import cddap_common as cp

SETTLE_US = 150_000
FIRST_ACTION_ID = 101


@dataclass
class Action:
    action_id: int
    t_bcast: int
    t_target: int
    expected: Set[int]
    executed: Dict[int, int] = field(default_factory=dict)      # id -> T_exec
    true_exec: Dict[int, int] = field(default_factory=dict)     # id -> ground truth
    late: Set[int] = field(default_factory=set)

    @property
    def missing(self) -> Set[int]:
        return self.expected - set(self.executed) - self.late

    @staticmethod
    def spread_ms(values: Dict[int, int]) -> Optional[float]:
        if len(values) < 2:
            return None
        return (max(values.values()) - min(values.values())) / 1000.0


class Master:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.key = cp.load_key(args.key)
        self.clock = cp.EpochClock()
        self.log = cp.PacketLog(os.path.join(args.log_dir, "server.log"), self.clock, args.verbose)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((args.host, args.port))
        self.seq = 0
        self.clients: Dict[int, Tuple[str, int]] = {}
        self.sync_counts: Dict[int, int] = {}
        self.seen: Set[Tuple[int, int, int]] = set()
        self.actions: Dict[int, Action] = {}

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def send(self, pkt: cp.Packet, client_id: int) -> None:
        data = cp.encode(pkt, self.key)
        self.sock.sendto(data, self.clients[client_id])
        self.log.packet("SEND", pkt, client_id, len(data))

    def on_sync_req(self, pkt: cp.Packet, addr: Tuple[str, int], t2: int, size: int) -> None:
        cid = pkt.client_id
        self.clients[cid] = addr
        self.sync_counts[cid] = self.sync_counts.get(cid, 0) + 1
        seq = self.next_seq()
        t3 = self.clock.local_us()                      # immediately before send
        resp = cp.Packet(cp.MSG_SYNC_RESP, 0, seq, pkt.ts1, t2, min(t3 - t2, cp.U32_MAX))
        data = cp.encode(resp, self.key)
        self.sock.sendto(data, addr)
        self.log.packet("RECV", pkt, cid, size)         # logged after send on purpose
        self.log.packet("SEND", resp, cid, len(data))

    def on_confirm(self, pkt: cp.Packet, size: int) -> None:
        cid = pkt.client_id
        self.log.packet("RECV", pkt, cid, size)
        action = self.actions.get(pkt.aux)
        if action is None or cid not in action.expected or pkt.ts1 != action.t_target:
            return
        if cid in action.executed or cid in action.late:
            return
        if pkt.flags & cp.FLAG_DRP:
            action.late.add(cid)
            return
        action.executed[cid] = pkt.ts2
        if len(pkt.payload) >= cp.EVAL_SIZE:
            action.true_exec[cid] = struct.unpack_from(cp.EVAL_FORMAT, pkt.payload)[0]

    def dispatch(self, action_id: int) -> None:
        t_bcast = self.clock.local_us()
        t_target = t_bcast + self.args.lead_ms * 1000
        self.actions[action_id] = Action(action_id, t_bcast, t_target, set(self.clients))
        for cid in sorted(self.clients):
            self.send(cp.Packet(cp.MSG_EXECUTE_AT, 0, self.next_seq(),
                                t_bcast, t_target, action_id), cid)
        print(f"[SERVER] EXECUTE_AT #{action_id} -> {len(self.clients)} clients "
              f"(lead {self.args.lead_ms} ms)", flush=True)

    def ready(self) -> bool:
        return (len(self.clients) >= self.args.clients
                and all(n >= self.args.sync_samples for n in self.sync_counts.values()))

    def run(self) -> int:
        a = self.args
        print(f"[SERVER] Listening on {a.host}:{a.port}, waiting for {a.clients} clients", flush=True)
        start = self.clock.local_us()
        next_dispatch: Optional[int] = None
        sent = 0
        while True:
            now = self.clock.local_us()
            if next_dispatch is None and self.ready():
                next_dispatch = now + SETTLE_US          # non-blocking settle margin
            if next_dispatch is None and now - start > a.start_timeout_s * 1_000_000:
                print(f"[SERVER] Start timeout: only {len(self.clients)} client(s) registered")
                return 2
            if next_dispatch is not None and sent < a.actions and now >= next_dispatch:
                self.dispatch(FIRST_ACTION_ID + sent)
                sent += 1
                next_dispatch += a.action_interval_ms * 1000
            if sent == a.actions:
                last = self.actions[FIRST_ACTION_ID + sent - 1]
                if (all(not x.missing for x in self.actions.values())
                        or now > last.t_target + a.confirm_timeout_ms * 1000):
                    break
            wait = 0.05
            if next_dispatch is not None and sent < a.actions:
                wait = min(wait, max(next_dispatch - now, 0) / 1e6)
            self.sock.settimeout(max(wait, 0.0002))
            try:
                data, addr = self.sock.recvfrom(cp.MAX_DATAGRAM + 1)
            except socket.timeout:
                continue
            except ConnectionResetError:                 # Windows ICMP side effect
                continue
            t2 = self.clock.local_us()                   # ingress timestamp first
            pkt = cp.decode(data, self.key)
            if pkt is None or pkt.client_id == 0:
                continue
            dedup = (pkt.client_id, pkt.msg_type, pkt.seq)
            if dedup in self.seen:
                continue
            self.seen.add(dedup)
            if pkt.msg_type == cp.MSG_SYNC_REQ:
                self.on_sync_req(pkt, addr, t2, len(data))
            elif pkt.msg_type == cp.MSG_ACTION_CONFIRM:
                self.on_confirm(pkt, len(data))
        return self.summarize()

    def summarize(self) -> int:
        fmt = lambda v: "n/a" if v is None else f"{v:.3f}"
        rows: List[dict] = []
        print("\n" + "=" * 78)
        print(f"{'Action':>6} {'Self-rep ms':>12} {'TRUE ms':>10} {'Executed':>9} "
              f"{'Misses':>7} {'No-conf':>8} {'Result':>7}")
        print("-" * 78)
        for x in self.actions.values():
            self_ms = x.spread_ms(x.executed)
            true_ms = x.spread_ms(x.true_exec)
            ok = (true_ms is not None and true_ms <= self.args.accept_ms
                  and not x.late and not x.missing)
            print(f"{x.action_id:>6} {fmt(self_ms):>12} {fmt(true_ms):>10} {len(x.executed):>9} "
                  f"{len(x.late):>7} {len(x.missing):>8} {'PASS' if ok else 'FAIL':>7}")
            rows.append({"action_id": x.action_id, "t_bcast_us": x.t_bcast,
                         "t_target_us": x.t_target, "expected": len(x.expected),
                         "executed": len(x.executed), "deadline_miss_count": len(x.late),
                         "no_confirm": len(x.missing),
                         "self_reported_divergence_ms": "" if self_ms is None else self_ms,
                         "execution_divergence_ms": "" if true_ms is None else true_ms,
                         "result": "PASS" if ok else "FAIL"})
        print("=" * 78)
        if self.args.csv_out and rows:
            os.makedirs(os.path.dirname(self.args.csv_out) or ".", exist_ok=True)
            with open(self.args.csv_out, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        return 0 if rows and all(r["result"] == "PASS" for r in rows) else 1

    def close(self) -> None:
        self.sock.close()
        self.log.close()


def bounded(lo: int, hi: int):
    def parse(text: str) -> int:
        value = int(text)
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"must be within [{lo}, {hi}]")
        return value
    return parse


def main() -> int:
    p = argparse.ArgumentParser(description="CDDAP Master Node")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--clients", type=bounded(1, 31), default=4)
    p.add_argument("--lead-ms", type=bounded(300, 1000), default=500)
    p.add_argument("--actions", type=bounded(1, 10000), default=5)
    p.add_argument("--action-interval-ms", type=bounded(1, 60000), default=800)
    p.add_argument("--sync-samples", type=bounded(1, 100), default=5)
    p.add_argument("--confirm-timeout-ms", type=bounded(1, 60000), default=1500)
    p.add_argument("--start-timeout-s", type=float, default=60.0)
    p.add_argument("--accept-ms", type=float, default=5.0, help="TRUE divergence pass limit")
    p.add_argument("--log-dir", default="logs")
    p.add_argument("--csv-out")
    p.add_argument("--key", help="pre-shared key; enables the HMAC trailer")
    p.add_argument("--realtime", action="store_true", help="SCHED_FIFO priority (Linux, root)")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()
    if args.realtime and not cp.enable_realtime():
        print("[SERVER] --realtime needs Linux and root; continuing normally")
    master = Master(args)
    try:
        return master.run()
    except KeyboardInterrupt:
        return 130
    finally:
        master.close()


if __name__ == "__main__":
    sys.exit(main())
