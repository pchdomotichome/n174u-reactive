#!/usr/bin/env python3
"""P6 checks: history ring buffer, downsampling, events and get_state payload."""
import copy
import importlib.util
import json
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
BASE = json.loads((ROOT / "config.json").read_text())


def gpu(idx=0, vram=4.0, power=10.0, util=0.0, temp=50.0):
    return {"index": idx, "vram_mb": vram, "power_w": power, "util": util, "temp": temp}


class HistoryTest(unittest.TestCase):
    def make(self):
        r = mod.Reactive.__new__(mod.Reactive)
        r.cfg = mod.validate_config(copy.deepcopy(BASE))
        r.gpus = []
        r.cpu_temp = None
        r.gpu_fresh_ts = 0.0
        r.gpu_state = {}
        r.gpu_active = {}
        r.last_busy = {}
        r.busy_since = {}
        r.k10 = "/nonexistent-k10"
        r.nct = "/nonexistent-nct"
        r.history = []
        r.events = []
        r.case_applied = 64
        r.gpu_led_last = {}
        r.glow = 0.0
        r.or_connected = True
        r.last_frame_ts = 0.0
        r.started_at = time.monotonic()
        r.manual_flag = mod.MANUAL_FLAG
        r.sched_active = None
        r.preview_strip = ["000000"] * 46
        r.preview_rings = ["000000"] * 16
        r.orclient = types.SimpleNamespace(acks_ok=1, acks_err=0, last_ack_status=0,
                                           last_ack_pkt=1050, last_ack_ts=0.0)
        return r

    def test_downsample(self):
        hist = [[i, i, None, None, None] for i in range(600)]
        out = mod.downsample_history(hist, 120)
        self.assertEqual(len(out), 120)
        self.assertEqual(out[0], hist[0])
        self.assertEqual(out[-1], hist[-1])
        short = hist[:10]
        self.assertEqual(mod.downsample_history(short, 120), short)

    def test_poll_history_events_and_cap(self):
        r = self.make()
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(util=0.0)]):
            r.poll_sensors(100.0)
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(util=50.0)]):
            r.poll_sensors(102.1)  # first busy sample
            r.poll_sensors(104.3)  # confirmed active (>= 2 s)
        self.assertEqual(len(r.history), 3)
        self.assertEqual(r.history[-1][1], 50.0)
        self.assertEqual(r.history[-1][4], 64)
        self.assertTrue(any("GPU0 free → active" in e["text"] for e in r.events))
        n_events = len(r.events)
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(util=50.0)]):
            for i in range(610):
                r.poll_sensors(105.0 + i)
        self.assertEqual(len(r.history), mod.HISTORY_MAX)
        self.assertEqual(len(r.events), n_events)  # state unchanged -> no new events

    def test_get_state_includes_history_and_events(self):
        r = self.make()
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(util=50.0)]):
            r.poll_sensors(102.1)
            for i in range(200):
                r.poll_sensors(103.0 + i)
        st = r.get_state()
        self.assertEqual(len(st["history"]["points"]), mod.HISTORY_POINTS)
        self.assertEqual(st["history"]["points"][-1], r.history[-1])
        self.assertGreaterEqual(len(st["events"]), 1)
        self.assertIn("scheduler", st)


if __name__ == "__main__":
    unittest.main(verbosity=2)
