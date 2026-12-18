#!/usr/bin/env python3
"""Userspace UDP impairment relay: a stand-in for `tc netem` without root.

Clients send to --listen-port; the relay forwards to the Master through one
upstream socket per client, delaying and dropping datagrams in BOTH directions.
It is an emulation, not netem: loss uses a two-state Markov chain whose
stationary loss rate equals --loss-pct.
"""
from __future__ import annotations

import argparse
import heapq
import random
import select
import signal
import socket
import sys
import time
from typing import Dict, List, Tuple

SPIN_S = 0.0007


class Link:
    """Impairment state for one (client, direction) pair."""

    def __init__(self, seed: str) -> None:
        self.rng = random.Random(seed)
        self.lost_last = False

    def plan(self, delay: float, jitter: float, loss: float, corr: float):
        """Return the delay in seconds, or None if the datagram is dropped."""
        p = loss + corr * (1 - loss) if self.lost_last else loss * (1 - corr)
        self.lost_last = self.rng.random() < p
        if self.lost_last:
            return None
        return max(0.0, self.rng.gauss(delay, jitter) if jitter else delay) / 1000.0


def parse_profile(text: str) -> List[Tuple[float, float, float]]:
    """'0:0:0,4:40:20' -> [(start_s, delay_ms, jitter_ms), ...]."""
    return [tuple(float(x) for x in part.split(":")) for part in text.split(",")]  # type: ignore


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--listen-port", type=int, default=9100)
    p.add_argument("--server-port", type=int, default=9000)
    p.add_argument("--delay-ms", type=float, default=0.0)
    p.add_argument("--jitter-ms", type=float, default=0.0, help="std dev of normal jitter")
    p.add_argument("--loss-pct", type=float, default=0.0)
    p.add_argument("--loss-corr-pct", type=float, default=0.0)
    p.add_argument("--seed", type=int, default=54)
    p.add_argument("--profile", help="time-varying delay/jitter, start_s:delay:jitter,...")
    a = p.parse_args()

    server = ("127.0.0.1", a.server_port)
    front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    front.bind(("127.0.0.1", a.listen_port))
    upstream: Dict[tuple, socket.socket] = {}                    # client addr -> socket
    owner: Dict[socket.socket, Tuple[tuple, int]] = {}           # socket -> (addr, cid)
    links: Dict[Tuple[int, str], Link] = {}
    queue: list = []
    order = dropped = forwarded = 0
    start = time.perf_counter()
    profile = parse_profile(a.profile) if a.profile else []
    running = True

    def stop(*_: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while running:
        now = time.perf_counter()
        while queue and queue[0][0] - now <= SPIN_S:
            due, _, sock, data, dest = heapq.heappop(queue)
            while time.perf_counter() < due:
                pass
            try:
                sock.sendto(data, dest)
                forwarded += 1
            except OSError:
                pass
            now = time.perf_counter()
        wait = min(0.1, queue[0][0] - now - SPIN_S) if queue else 0.1
        ready, _, _ = select.select([front, *owner], [], [], max(wait, 0))
        for sock in ready:
            try:
                data, addr = sock.recvfrom(2048)
            except OSError:
                continue
            arrived = time.perf_counter()
            if sock is front:
                cid = data[3] & 0x1F if len(data) > 3 else 0
                if addr not in upstream:
                    up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    up.bind(("127.0.0.1", 0))
                    upstream[addr] = up
                    owner[up] = (addr, cid)
                out, dest, direction = upstream[addr], server, "up"
            else:
                client_addr, cid = owner[sock]
                out, dest, direction = front, client_addr, "down"
            link = links.setdefault((cid, direction), Link(f"{a.seed}:{cid}:{direction}"))
            delay, jitter = a.delay_ms, a.jitter_ms
            for begin, d, j in profile:
                if arrived - start >= begin:
                    delay, jitter = d, j
            wait_s = link.plan(delay, jitter, a.loss_pct / 100, a.loss_corr_pct / 100)
            if wait_s is None:
                dropped += 1
                continue
            order += 1
            heapq.heappush(queue, (arrived + wait_s, order, out, data, dest))
    print(f"[PROXY] forwarded={forwarded} dropped={dropped}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
