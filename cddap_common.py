"""Shared CDDAP v1.0 definitions: wire codec, clock, offset estimator, packet log.

Standard library only. Imported by server.py, client.py and the tests.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import statistics
import struct
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Optional, Tuple

HEADER_FORMAT = "!BBBBIQQI"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)          # 28 bytes
EVAL_FORMAT = "!Qq"                                   # t_true_exec, theta_bar
EVAL_SIZE = struct.calcsize(EVAL_FORMAT)              # 16 bytes
AUTH_SIZE = 16                                        # truncated HMAC-SHA256
MAX_DATAGRAM = 256

PROTOCOL_ID = 0xCD
VERSION = 0x01
MSG_SYNC_REQ = 0x01
MSG_SYNC_RESP = 0x02
MSG_EXECUTE_AT = 0x03
MSG_ACTION_CONFIRM = 0x04
MSG_NAMES = {MSG_SYNC_REQ: "SYNC_REQ", MSG_SYNC_RESP: "SYNC_RESP",
             MSG_EXECUTE_AT: "EXECUTE_AT", MSG_ACTION_CONFIRM: "ACTION_CONFIRM"}

FLAG_URG = 0x80
FLAG_DRP = 0x40
FLAG_LCK = 0x20
CLIENT_ID_MASK = 0x1F
U32_MAX = 0xFFFFFFFF


@dataclass(frozen=True)
class Packet:
    """One decoded CDDAP datagram (header fields plus payload)."""
    msg_type: int
    flags: int
    seq: int
    ts1: int
    ts2: int
    aux: int
    payload: bytes = b""

    @property
    def client_id(self) -> int:
        return self.flags & CLIENT_ID_MASK


def _tag(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, body, hashlib.sha256).digest()[:AUTH_SIZE]


def encode(pkt: Packet, key: Optional[bytes] = None) -> bytes:
    """Serialize a packet; append the authentication trailer when a key is set."""
    data = struct.pack(HEADER_FORMAT, PROTOCOL_ID, VERSION, pkt.msg_type, pkt.flags,
                       pkt.seq & U32_MAX, pkt.ts1, pkt.ts2, pkt.aux & U32_MAX) + pkt.payload
    if key:
        data += _tag(key, data)
    if len(data) > MAX_DATAGRAM:
        raise ValueError(f"datagram of {len(data)} bytes exceeds {MAX_DATAGRAM}")
    return data


def decode(data: bytes, key: Optional[bytes] = None) -> Optional[Packet]:
    """Return a Packet, or None if the datagram must be silently discarded."""
    if not HEADER_SIZE <= len(data) <= MAX_DATAGRAM:
        return None
    if data[0] != PROTOCOL_ID or data[1] != VERSION or data[2] not in MSG_NAMES:
        return None
    if key:
        if len(data) < HEADER_SIZE + AUTH_SIZE:
            return None
        data, tag = data[:-AUTH_SIZE], data[-AUTH_SIZE:]
        if not hmac.compare_digest(tag, _tag(key, data)):
            return None
    _, _, msg_type, flags, seq, ts1, ts2, aux = struct.unpack_from(HEADER_FORMAT, data)
    return Packet(msg_type, flags, seq, ts1, ts2, aux, data[HEADER_SIZE:])


def enable_realtime(priority: int = 20) -> bool:
    """Try SCHED_FIFO (Linux, needs root). Returns True on success."""
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(priority))  # type: ignore[attr-defined]
        return True
    except (AttributeError, PermissionError, OSError):
        return False


def load_key(cli_value: Optional[str]) -> Optional[bytes]:
    """Pre-shared key from --key or the CDDAP_KEY environment variable."""
    value = cli_value or os.environ.get("CDDAP_KEY")
    return value.encode() if value else None


class EpochClock:
    """Microsecond epoch clock that is immune to wall-clock steps.

    The wall clock is read once and then advanced with the monotonic
    performance counter. The anchor is the tightest of several observed
    wall-clock ticks, which also hides the ~15.6 ms granularity of
    time.time_ns() on Windows before Python 3.13.
    """

    def __init__(self, skew_us: int = 0) -> None:
        self.skew_us = skew_us
        best: Optional[Tuple[int, int, int]] = None
        for _ in range(8):
            last = time.time_ns()
            while True:
                before = time.perf_counter_ns()
                wall = time.time_ns()
                after = time.perf_counter_ns()
                if wall != last:
                    break
            if best is None or after - before < best[0]:
                best = (after - before, wall, (before + after) // 2)
        _, self._wall_ns, self._perf_ns = best  # type: ignore[misc]

    def true_us(self) -> int:
        """Unskewed time: the evaluation ground truth on a single host."""
        return (self._wall_ns + time.perf_counter_ns() - self._perf_ns) // 1000

    def local_us(self) -> int:
        """T_local = T_true + injected skew."""
        return self.true_us() + self.skew_us


class OffsetEstimator:
    """Sliding window of (RTT, theta) samples with lowest-RTT-half filtering."""

    STEP_GUARD_US = 2000

    def __init__(self, window: int = 5, jitter_thresh_us: float = 5000.0) -> None:
        if window < 1:
            raise ValueError("window must be >= 1")
        self.window = window
        self.jitter_thresh_us = jitter_thresh_us
        self.samples: Deque[Tuple[int, float]] = deque(maxlen=window)
        self.steps_detected = 0

    @staticmethod
    def measure(t1: int, t2: int, t3: int, t4: int) -> Tuple[int, float]:
        rtt = (t4 - t1) - (t3 - t2)
        theta = ((t2 - t1) + (t3 - t4)) / 2
        return rtt, theta

    def add(self, rtt_us: int, theta_us: float) -> bool:
        """Insert a sample. Returns False if it was rejected (RTT <= 0)."""
        if rtt_us <= 0:
            return False
        if self.samples:
            # With non-negative one-way delays the true offset lies within
            # theta +/- RTT/2. Two samples whose intervals do not overlap
            # prove that a clock stepped between them: discard the history.
            best_rtt, best_theta = min(self.samples)
            if abs(theta_us - best_theta) > (rtt_us + best_rtt) / 2 + self.STEP_GUARD_US:
                self.samples.clear()
                self.steps_detected += 1
        self.samples.append((rtt_us, theta_us))
        return True

    @property
    def full(self) -> bool:
        return len(self.samples) == self.window

    def theta_bar(self) -> int:
        if not self.samples:
            return 0
        best: List[Tuple[int, float]] = sorted(self.samples)[:math.ceil(len(self.samples) / 2)]
        return round(statistics.fmean(theta for _, theta in best))

    def sigma_rtt_us(self) -> float:
        if len(self.samples) < 2:
            return 0.0
        return statistics.pstdev(rtt for rtt, _ in self.samples)

    def converged(self) -> bool:
        return self.full and self.sigma_rtt_us() < self.jitter_thresh_us


class PacketLog:
    """Buffered microsecond packet log (no per-packet console I/O by default)."""

    def __init__(self, path: str, clock: EpochClock, verbose: bool = False) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._file = open(path, "w", encoding="utf-8")
        self._clock = clock
        self._verbose = verbose

    def note(self, text: str) -> None:
        line = f"[{self._clock.local_us()}] {text}"
        self._file.write(line + "\n")
        if self._verbose:
            print(line)

    def packet(self, direction: str, pkt: Packet, peer_id: int, size: int) -> None:
        self.note(f"{direction:<4} | {MSG_NAMES[pkt.msg_type]:<14} | Client={peer_id:<2} | "
                  f"Seq={pkt.seq:<5} | Flags=0x{pkt.flags:02X} | TS1={pkt.ts1} | "
                  f"TS2={pkt.ts2} | Aux={pkt.aux} | Len={size}")

    def close(self) -> None:
        self._file.close()
