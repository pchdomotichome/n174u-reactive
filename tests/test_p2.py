#!/usr/bin/env python3
"""P2 checks: SDK ACK parsing, phase accumulators, frame diff."""
import copy
import importlib.util
import json
import socket
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
BASE = json.loads((ROOT / "config.json").read_text())


class AckTest(unittest.TestCase):
    def test_drain_acks_fragmented_and_error(self):
        c = mod.OpenRGBClient("127.0.0.1", 6742)
        a, b = socket.socketpair()
        try:
            c.sock = a
            pkt = struct.pack("<4sIII", b"ORGB", 2, 10, 8) + struct.pack("<II", 1050, 0)
            b.sendall(pkt[:10])
            c.drain()
            self.assertEqual(c.acks_ok, 0)
            b.sendall(pkt[10:])
            c.drain()
            self.assertEqual(c.acks_ok, 1)
            self.assertEqual(c.last_ack_pkt, 1050)
            self.assertEqual(c.last_ack_status, 0)
            pkt2 = struct.pack("<4sIII", b"ORGB", 2, 10, 8) + struct.pack("<II", 1050, 5)
            b.sendall(pkt2)
            c.drain()
            self.assertEqual(c.acks_err, 1)
            self.assertEqual(c.last_ack_status, 5)
            b.sendall(b"XXXX" + b"\0" * 12)
            with self.assertRaises(ConnectionError):
                c.drain()
        finally:
            a.close()
            b.close()


def make_daemon():
    r = mod.Reactive.__new__(mod.Reactive)
    r.cfg = mod.validate_config(copy.deepcopy(BASE))
    r.gpus = [{"index": 0, "temp": 50.0, "util": 0.0, "power_w": 10.0, "vram_mb": 4.0}]
    r.cpu_temp = 45.0
    r.gpu_state = {0: "active"}
    r.glow = 1.0
    r.phase_breathe = 0.0
    r.phase_rainbow = 0.0
    r.phase_wave = 0.0
    r.phase_move = 0.0
    r.preview_strip = ["000000"] * 46
    r.preview_rings = "000000"
    return r


class PhaseTest(unittest.TestCase):
    def test_phase_accumulators_continue_across_speed_change(self):
        r = make_daemon()
        r.frame_colors(0.0, 1.0)
        self.assertAlmostEqual(r.phase_move, 35.0, places=3)
        self.assertAlmostEqual(r.phase_breathe, 2 * 3.141592653589793 / 4, places=3)
        r.cfg["strip"]["sweep_speed_leds_s"] = 70.0
        r.frame_colors(0.0, 1.0)
        self.assertAlmostEqual(r.phase_move, 105.0, places=3)
        r.cfg["effects"]["breathe_period_s"] = 2.0
        r.frame_colors(0.0, 1.0)
        # 1.0 s at period 4 (twice) + 1.0 s at period 2 -> 2*pi, wrapped to 0
        self.assertAlmostEqual(r.phase_breathe, 0.0, places=3)

    def test_frame_length_and_preview(self):
        r = make_daemon()
        colors, ring = r.frame_colors(0.0, 0.1)
        self.assertEqual(len(colors), 63)
        self.assertEqual(len(r.preview_strip), 46)


class FrameDiffTest(unittest.TestCase):
    def test_send_frame_skips_identical(self):
        r = make_daemon()
        r.or_connected = True
        r.or_dev_id = 2
        r.last_sent_colors = None
        r.last_frame_ts = 0.0

        class FakeClient:
            def __init__(self):
                self.sent = []
                self.drains = 0

            def drain(self):
                self.drains += 1

            def send_leds(self, dev, colors):
                self.sent.append(list(colors))

            def close(self):
                pass

        fc = FakeClient()
        r.orclient = fc
        colors, _ = r.frame_colors(0.0, 0.1)
        r.send_frame(colors, 1.0)
        r.send_frame(list(colors), 2.0)
        self.assertEqual(len(fc.sent), 1)
        self.assertEqual(fc.drains, 2)
        colors2 = list(colors)
        colors2[0] = (1, 2, 3)
        r.send_frame(colors2, 3.0)
        self.assertEqual(len(fc.sent), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
