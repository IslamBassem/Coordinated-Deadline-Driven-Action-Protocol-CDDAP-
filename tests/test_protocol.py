"""Run with: python3 -m unittest discover -s tests -v"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cddap_common as cp  # noqa: E402

SAMPLE = ("cd010300" "0000002a" "0006439efdb2a120" "0006439efdba4240" "00000069")


class CodecTests(unittest.TestCase):
    packet = cp.Packet(cp.MSG_EXECUTE_AT, 0, 42, 1763200000500000, 1763200001000000, 105)

    def test_header_matches_rfc_hex_dump(self):
        self.assertEqual(cp.HEADER_SIZE, 28)
        self.assertEqual(cp.encode(self.packet).hex(), SAMPLE)
        self.assertEqual(cp.decode(bytes.fromhex(SAMPLE)), self.packet)

    def test_malformed_datagrams_are_discarded(self):
        good = bytes.fromhex(SAMPLE)
        for bad in (good[:27], b"\x00" + good[1:], good[:1] + b"\x02" + good[2:],
                    good[:2] + b"\x09" + good[3:], good + bytes(229)):
            self.assertIsNone(cp.decode(bad))

    def test_hmac_trailer(self):
        data = cp.encode(self.packet, b"secret")
        self.assertEqual(len(data), 44)
        self.assertEqual(cp.decode(data, b"secret"), self.packet)
        self.assertIsNone(cp.decode(data[:-1] + bytes([data[-1] ^ 1]), b"secret"))
        self.assertIsNone(cp.decode(data, b"wrong"))
        self.assertIsNone(cp.decode(cp.encode(self.packet), b"secret"))


class EstimatorTests(unittest.TestCase):
    def test_measure_reconstructs_offset(self):
        # client is 30 ms behind, 10 ms each way, 100 us server turnaround
        self.assertEqual(cp.OffsetEstimator.measure(0, 40_000, 40_100, 20_100), (20_000, 30_000))

    def test_lowest_rtt_half(self):
        est = cp.OffsetEstimator(5)
        for rtt, theta in ((10_000, 100), (90_000, 9000), (11_000, 200), (80_000, -9000),
                           (12_000, 300)):
            est.add(rtt, theta)
        self.assertEqual(est.theta_bar(), 200)

    def test_rejects_non_positive_rtt(self):
        est = cp.OffsetEstimator()
        self.assertFalse(est.add(0, 1))
        self.assertFalse(est.add(-5, 1))

    def test_clock_step_flushes_window(self):
        est = cp.OffsetEstimator(5)
        for _ in range(5):
            est.add(1000, 0)
        self.assertTrue(est.converged())
        est.add(1000, 500_000)
        self.assertEqual((est.steps_detected, est.theta_bar(), est.full), (1, 500_000, False))


class LateDropTest(unittest.TestCase):
    """A fake Master drives a real client process through the late-drop path."""

    def test_expired_and_duplicate_commands(self):
        master = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        master.bind(("127.0.0.1", 0))
        master.settimeout(5)
        clock, seq, confirms = cp.EpochClock(), 0, []
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.Popen(
                [sys.executable, os.path.join(ROOT, "client.py"), "--client-id", "7",
                 "--skew-ms", "25", "--duration", "2", "--log-dir", tmp,
                 "--server-port", str(master.getsockname()[1])], stdout=subprocess.DEVNULL)
            probes = 0
            try:
                while True:
                    master.settimeout(5 if probes < 8 else 1)
                    data, addr = master.recvfrom(256)
                    pkt, now = cp.decode(data), clock.true_us()
                    if pkt.msg_type == cp.MSG_ACTION_CONFIRM:
                        confirms.append(pkt)
                        continue
                    probes += 1
                    seq += 1
                    master.sendto(cp.encode(cp.Packet(2, 0, seq, pkt.ts1, now, 1)), addr)
                    if probes == 7:
                        seq += 1
                        late = cp.encode(cp.Packet(3, 0, seq, now - 600_000, now - 100_000, 900))
                        master.sendto(late, addr)
                        master.sendto(late, addr)          # duplicate must be ignored
            except (socket.timeout, ConnectionResetError):
                pass
            finally:
                proc.wait(timeout=10)
                master.close()
        self.assertEqual(len(confirms), 1)
        self.assertTrue(confirms[0].flags & cp.FLAG_DRP)
        self.assertEqual((confirms[0].ts2, confirms[0].aux, confirms[0].client_id), (0, 900, 7))
        self.assertEqual(confirms[0].payload, b"")


if __name__ == "__main__":
    unittest.main()
