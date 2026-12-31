#!/usr/bin/env python3
"""P1 checks: nvidia-smi parser, GPU activity hysteresis, fan timing/channels."""
import copy
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
BASE = json.loads((ROOT / "config.json").read_text())


def gpu(idx=0, vram=22964.0, power=10.0, util=0.0, temp=45.0):
    return {"index": idx, "vram_mb": vram, "power_w": power, "util": util, "temp": temp}


class ParserTest(unittest.TestCase):
    def run_csv(self, text):
        with mock.patch.object(mod.subprocess, "check_output", return_value=text):
            return mod.read_gpus()

    def test_normal(self):
        out = self.run_csv("0, 22964, 11.5, 0, 44\n1, 4, 10.0, 0, 40\n")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["index"], 0)
        self.assertEqual(out[0]["vram_mb"], 22964.0)
        self.assertEqual(out[0]["power_w"], 11.5)
        self.assertEqual(out[0]["temp"], 44.0)

    def test_na_and_quoted_comma(self):
        out = self.run_csv('0, "1024,5", [N/A], "5,0", "45,5"\n')
        self.assertEqual(out[0]["vram_mb"], 1024.5)
        self.assertEqual(out[0]["power_w"], 0.0)
        self.assertEqual(out[0]["util"], 5.0)
        self.assertEqual(out[0]["temp"], 45.5)

    def test_na_temp_kept_none(self):
        out = self.run_csv("0, 100, 20, 0, [N/A]\n")
        self.assertIsNone(out[0]["temp"])
        self.assertEqual(out[0]["power_w"], 20.0)

    def test_failure_returns_none(self):
        with mock.patch.object(mod.subprocess, "check_output", side_effect=subprocess.TimeoutExpired("x", 4)):
            self.assertIsNone(mod.read_gpus())
        self.assertIsNone(self.run_csv("garbage\n"))
        self.assertIsNone(self.run_csv(""))


class HysteresisTest(unittest.TestCase):
    def make(self):
        r = mod.Reactive.__new__(mod.Reactive)
        r.cfg = mod.validate_config(copy.deepcopy(BASE))
        r.gpus = []
        r.gpu_fresh_ts = 0.0
        r.gpu_state = {}
        r.gpu_active = {}
        r.last_busy = {}
        r.busy_since = {}
        r.cpu_temp = None
        r.k10 = "/nonexistent-k10"
        r.nct = "/nonexistent-nct"
        return r

    def test_confirm_and_hold(self):
        r = self.make()
        table = [
            (100.0, gpu(util=50, power=100, temp=50), "loaded"),
            (101.0, gpu(util=50, power=100, temp=50), "loaded"),
            (102.1, gpu(util=50, power=100, temp=50), "active"),
            (103.0, gpu(util=0, power=10, temp=48), "active"),
            (107.3, gpu(util=0, power=10, temp=45), "loaded"),
        ]
        for t, row, expect in table:
            with mock.patch.object(mod, "read_gpus", return_value=[row]):
                r.poll_sensors(t)
            self.assertEqual(r.gpu_state.get(0), expect, "at t=%s" % t)

    def test_missing_gpu_clears_state(self):
        r = self.make()
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(0), gpu(1)]):
            r.poll_sensors(100.0)
        self.assertEqual(set(r.gpu_state), {0, 1})
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(0)]):
            r.poll_sensors(101.0)
        self.assertEqual(set(r.gpu_state), {0})

    def test_stale_gpu_cleared(self):
        r = self.make()
        with mock.patch.object(mod, "read_gpus", return_value=[gpu(0)]):
            r.poll_sensors(100.0)
        with mock.patch.object(mod, "read_gpus", return_value=None):
            r.poll_sensors(104.0)
            self.assertEqual(set(r.gpu_state), {0})  # still within grace
            r.poll_sensors(106.0)
            self.assertEqual(r.gpus, [])
            self.assertEqual(r.gpu_state, {})


class FansTest(unittest.TestCase):
    def make(self, td):
        for f in ("pwm6", "pwm6_enable", "pwm2", "pwm2_enable"):
            Path(td, f).write_text("0\n")
        r = mod.Reactive.__new__(mod.Reactive)
        r.cfg = mod.validate_config(copy.deepcopy(BASE))
        r.nct = td
        r.gpus = [gpu(temp=70.0)]
        r.cpu_temp = None
        r.gpu_state = {0: "free"}
        r.case_applied = None
        r.case_smooth = None
        r.case_chan = None
        r.cpu_chan = None
        r.cpu_boost_on = False
        r.last_fan_t = 100.0
        return r

    def test_timing_and_boost_channels(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            r.update_fans(100.0)
            self.assertEqual(Path(td, "pwm6_enable").read_text().strip(), "1")
            self.assertEqual(Path(td, "pwm6").read_text().strip(), "175")
            self.assertEqual(Path(td, "pwm2_enable").read_text().strip(), "1")
            self.assertEqual(Path(td, "pwm2").read_text().strip(), "255")
            self.assertEqual(r.case_chan, 6)
            self.assertEqual(r.cpu_chan, 2)
            self.assertTrue(r.cpu_boost_on)
            # one second later temp drops to 50: fall must use real dt=1s, not 0.1s
            r.gpus = [gpu(temp=50.0)]
            r.update_fans(101.0)
            self.assertAlmostEqual(r.case_smooth, 68.5, places=3)
            self.assertEqual(Path(td, "pwm6").read_text().strip(), "168")
            # GPU no longer hot -> CPU fan returns to auto
            self.assertEqual(Path(td, "pwm2_enable").read_text().strip(), "5")
            self.assertFalse(r.cpu_boost_on)
            self.assertIsNone(r.cpu_chan)

    def test_channel_change_releases_old(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            Path(td, "pwm7").write_text("0\n")
            Path(td, "pwm7_enable").write_text("0\n")
            r.update_fans(100.0)
            self.assertEqual(Path(td, "pwm6_enable").read_text().strip(), "1")
            r.cfg["fans"]["case_pwm"] = 7
            r.update_fans(101.0)
            self.assertEqual(Path(td, "pwm6_enable").read_text().strip(), "5")
            self.assertEqual(Path(td, "pwm7_enable").read_text().strip(), "1")
            self.assertEqual(r.case_chan, 7)

    def test_no_temps_restores_auto(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            r.update_fans(100.0)
            r.gpus = []
            r.cpu_temp = None
            r.update_fans(101.0)
            self.assertEqual(Path(td, "pwm6_enable").read_text().strip(), "5")
            self.assertEqual(Path(td, "pwm2_enable").read_text().strip(), "5")
            self.assertIsNone(r.case_chan)
            self.assertIsNone(r.cpu_chan)


if __name__ == "__main__":
    unittest.main(verbosity=2)
