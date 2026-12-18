#!/usr/bin/env python3
"""CDDAP Executor Node: adaptive clock sync and deadline-driven execution.

Single-threaded event loop. FSM:
UNSYNCHRONIZED -> SYNCHRONIZED -> ACTION_BUFFERED -> CONFIRMING -> SYNCHRONIZED
"""
from __future__ import annotations

import argparse
import csv
import os
import socket
import struct
import sys
import time
from typing import Dict, Optional, Set, Tuple

import cddap_common as cp

SPIN_MARGIN_US = 20000      # final busy-wait
COARSE_GUARD_US = 20_000   # stop servicing the socket this close to a deadline
EVENT_FIELDS = ["action_id", "status", "t_target_us", "arrival_true_us",
                "t_exec_us", "t_true_exec_us", "theta_bar_us"]
SYNC_FIELDS = ["true_us", "rtt_us", "theta_sample_us", "theta_bar_us", "offset_error_us",
               "sigma_rtt_us", "urg", "lck", "interval_ms"]


class Executor:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.cid = args.client_id
        self.key = cp.load_key(args.key)
        self.clock = cp.EpochClock(skew_us=round(args.skew_ms * 1000))
        self.server = (socket.gethostbyname(args.server_host), args.server_port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        base = os.path.join(args.log_dir, f"client_{self.cid}")
        self.log = cp.PacketLog(base + ".log", self.clock, args.verbose)
        self.events_file = open(base + "_events.csv", "w", newline="", encoding="utf-8")
        self.sync_file = open(base + "_sync.csv", "w", newline="", encoding="utf-8")
        self.events = csv.DictWriter(self.events_file, fieldnames=EVENT_FIELDS)
        self.sync = csv.DictWriter(self.sync_file, fieldnames=SYNC_FIELDS)
        self.events.writeheader()
        self.sync.writeheader()
        self.est = cp.OffsetEstimator(args.window, args.jitter_thresh_ms * 1000)
        self.state = "UNSYNCHRONIZED"
        self.locked = False
        self.seq = 0
        self.outstanding: Dict[int, int] = {}               # T1 -> seq
        self.pending: Dict[int, Tuple[int, int]] = {}       # action -> (T_target, arrival)
        self.seen_actions: Set[int] = set()
        self.seen_master_seq: Set[int] = set()
        self.deadline_miss_count = 0
        self.executed = 0

    # ---------------------------------------------------------------- helpers
    def adjusted_us(self) -> int:
        return self.clock.local_us() + self.est.theta_bar()

    def set_state(self, new: str) -> None:
        if new != self.state:
            self.log.note(f"STATE {self.state} -> {new}")
            self.state = new

    def interval_ms(self) -> int:
        return self.args.steady_ms if self.locked else self.args.burst_ms

    def flags(self) -> int:
        return (cp.FLAG_LCK if self.locked else cp.FLAG_URG) | self.cid

    def send(self, pkt: cp.Packet) -> None:
        data = cp.encode(pkt, self.key)
        self.sock.sendto(data, self.server)
        self.log.packet("SEND", pkt, self.cid, len(data))

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    # ----------------------------------------------------------- sync handling
    def send_probe(self) -> None:
        seq = self.next_seq()
        t1 = self.clock.local_us()
        self.outstanding[t1] = seq
        self.send(cp.Packet(cp.MSG_SYNC_REQ, self.flags(), seq, t1, 0, 0))
        for old in [k for k in self.outstanding if t1 - k > 5_000_000]:
            del self.outstanding[old]                        # probe considered lost

    def on_sync_resp(self, pkt: cp.Packet, t4: int) -> None:
        if self.outstanding.pop(pkt.ts1, None) is None:
            return                                           # duplicate or stale
        rtt, theta = self.est.measure(pkt.ts1, pkt.ts2, pkt.ts2 + pkt.aux, t4)
        if not self.est.add(rtt, theta):
            return
        was_locked, self.locked = self.locked, self.est.converged()
        if was_locked != self.locked:
            self.log.note("CLOCK " + ("LOCKED (steady cadence)" if self.locked
                                      else "UNLOCKED (urgent burst)"))
        if self.state == "UNSYNCHRONIZED" and self.est.full:
            self.set_state("SYNCHRONIZED")
        theta_bar = self.est.theta_bar()
        self.sync.writerow({
            "true_us": self.clock.true_us(), "rtt_us": rtt, "theta_sample_us": theta,
            "theta_bar_us": theta_bar,
            "offset_error_us": theta_bar + self.clock.skew_us,   # true offset = -skew
            "sigma_rtt_us": round(self.est.sigma_rtt_us(), 1),
            "urg": int(not self.locked), "lck": int(self.locked),
            "interval_ms": self.interval_ms()})

    # --------------------------------------------------------- action handling
    def on_execute_at(self, pkt: cp.Packet) -> None:
        arrival_true = self.clock.true_us()
        action_id, t_target = pkt.aux, pkt.ts2
        if action_id in self.seen_actions:
            return                                           # idempotency
        if not self.est.samples:
            self.log.note(f"IGNORE Action {action_id}: no clock estimate yet")
            return
        self.seen_actions.add(action_id)
        if not self.est.full:
            self.log.note(f"WARN Action {action_id}: only {len(self.est.samples)} sync samples")
        if self.adjusted_us() > t_target:
            self.deadline_miss_count += 1
            self.log.note(f"LATE_DROP Action {action_id} by {self.adjusted_us() - t_target} us")
            self.send(cp.Packet(cp.MSG_ACTION_CONFIRM, cp.FLAG_DRP | self.flags(),
                                self.next_seq(), t_target, 0, action_id))
            self.record(action_id, "LATE_DROP", t_target, arrival_true)
            return
        self.pending[action_id] = (t_target, arrival_true)
        self.set_state("ACTION_BUFFERED")

    def execute(self, action_id: int) -> None:
        t_target, arrival_true = self.pending.pop(action_id)
        theta_bar = self.est.theta_bar()                     # frozen for this firing
        deadline = t_target - theta_bar                      # in local clock units
        remaining = deadline - self.clock.local_us()
        if remaining > SPIN_MARGIN_US:
            time.sleep((remaining - SPIN_MARGIN_US) / 1e6)
        local = self.clock.local_us
        while local() < deadline:
            pass
        t_true = self.clock.true_us()                        # the "action"
        t_exec = local() + theta_bar
        self.set_state("CONFIRMING")
        self.send(cp.Packet(cp.MSG_ACTION_CONFIRM, self.flags(), self.next_seq(), t_target,
                            t_exec, action_id, struct.pack(cp.EVAL_FORMAT, t_true, theta_bar)))
        self.executed += 1
        self.record(action_id, "EXECUTED", t_target, arrival_true, t_exec, t_true)
        self.set_state("ACTION_BUFFERED" if self.pending else "SYNCHRONIZED")
        # Replies that queued while we were spinning have inflated T4: discard them.
        self.outstanding.clear()

    def record(self, action_id: int, status: str, t_target: int, arrival: int,
               t_exec: int = 0, t_true: int = 0) -> None:
        self.events.writerow({"action_id": action_id, "status": status, "t_target_us": t_target,
                              "arrival_true_us": arrival, "t_exec_us": t_exec,
                              "t_true_exec_us": t_true, "theta_bar_us": self.est.theta_bar()})
        self.events_file.flush()

    # --------------------------------------------------------------- main loop
    def run(self) -> None:
        a = self.args
        start = self.clock.true_us()
        last_heard: Optional[int] = None
        next_probe = start
        while True:
            now = self.clock.true_us()
            if a.duration and now - start >= a.duration * 1e6:
                break
            if not self.pending:
                if last_heard and now - last_heard > a.idle_exit_s * 1e6:
                    break                                    # master has finished
                if not last_heard and now - start > a.connect_timeout_s * 1e6:
                    self.log.note("Master never answered")
                    break
            wake = next_probe
            if self.pending:
                action_id = min(self.pending, key=lambda k: self.pending[k][0])
                due = self.pending[action_id][0] - self.adjusted_us()
                if due <= COARSE_GUARD_US:
                    self.execute(action_id)
                    continue
                wake = min(wake, now + due - COARSE_GUARD_US)
            if now >= next_probe:
                self.send_probe()
                next_probe = now + self.interval_ms() * 1000
                continue
            self.sock.settimeout(max((wake - now) / 1e6, 0.0002))
            try:
                data, addr = self.sock.recvfrom(cp.MAX_DATAGRAM + 1)
            except socket.timeout:
                continue
            except ConnectionResetError:
                time.sleep(0.02)
                continue
            t4 = self.clock.local_us()
            pkt = cp.decode(data, self.key)
            if pkt is None or addr != self.server or pkt.client_id != 0:
                continue
            if pkt.seq in self.seen_master_seq:
                continue
            self.seen_master_seq.add(pkt.seq)
            last_heard = self.clock.true_us()
            self.log.packet("RECV", pkt, self.cid, len(data))
            was_locked = self.locked
            if pkt.msg_type == cp.MSG_SYNC_RESP:
                self.on_sync_resp(pkt, t4)
                if was_locked and not self.locked:           # jitter spike: probe now
                    next_probe = min(next_probe, last_heard + a.burst_ms * 1000)
            elif pkt.msg_type == cp.MSG_EXECUTE_AT:
                self.on_execute_at(pkt)
        print(f"[CLIENT {self.cid}] executed={self.executed} "
              f"late_drops={self.deadline_miss_count} theta_bar={self.est.theta_bar()} us", flush=True)

    def close(self) -> None:
        self.sock.close()
        self.log.close()
        self.events_file.close()
        self.sync_file.close()


def client_id_type(text: str) -> int:
    value = int(text)
    if not 1 <= value <= 31:
        raise argparse.ArgumentTypeError("Client_ID must be 1..31")
    return value


def main() -> int:
    p = argparse.ArgumentParser(description="CDDAP Executor Node")
    p.add_argument("--client-id", "--id", dest="client_id", type=client_id_type, required=True)
    p.add_argument("--server-host", "--host", dest="server_host", default="127.0.0.1")
    p.add_argument("--server-port", "--port", dest="server_port", type=int, default=9000)
    p.add_argument("--skew-ms", type=float, default=0.0)
    p.add_argument("--window", type=int, default=5)
    p.add_argument("--burst-ms", type=int, default=100)
    p.add_argument("--steady-ms", type=int, default=500)
    p.add_argument("--jitter-thresh-ms", type=float, default=5.0)
    p.add_argument("--duration", type=float, help="stop after this many seconds")
    p.add_argument("--idle-exit-s", type=float, default=3.0, help="exit after master silence")
    p.add_argument("--connect-timeout-s", type=float, default=60.0)
    p.add_argument("--log-dir", default="logs")
    p.add_argument("--key", help="pre-shared key; enables the HMAC trailer")
    p.add_argument("--verbose", action="store_true")
    node = Executor(p.parse_args())
    try:
        node.run()
    except KeyboardInterrupt:
        return 130
    finally:
        node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
