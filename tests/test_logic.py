#!/usr/bin/env python3
"""Small self-check for pure logic in n174u-reactive.py (no hardware required)."""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_reactive():
    cfg = json.loads((ROOT / "config.json").read_text())
    r = mod.Reactive.__new__(mod.Reactive)
    r.cfg = cfg
    r.gpu_state = {0: "active", 1: "active"}
    r.gpus = [
        {"index": 0, "temp": 55.0, "util": 80.0, "power_w": 200.0, "vram_mb": 22000.0},
        {"index": 1, "temp": 50.0, "util": 0.0, "power_w": 10.0, "vram_mb": 4.0},
    ]
    r.cpu_temp = 46.0
    r.anim_origin = 0.0
    r.phase_breathe = 0.0
    r.phase_rainbow = 0.0
    r.phase_wave = 0.0
    r.phase_move = 0.0
    r.glow = 1.0
    r.preview_strip = ["000000"] * int(cfg["strip"]["leds"])
    r.preview_rings = ["000000"] * int(cfg["rings"]["leds"])
    return r


class LogicTest(unittest.TestCase):
    def test_curve_pwm(self):
        curve = [[50, 60], [55, 95], [62, 135], [85, 255]]
        self.assertEqual(mod.curve_pwm(40, curve), 60)
        self.assertEqual(mod.curve_pwm(50, curve), 60)
        self.assertEqual(mod.curve_pwm(55, curve), 95)
        self.assertEqual(mod.curve_pwm(58.5, curve), 115)
        self.assertEqual(mod.curve_pwm(85, curve), 255)
        self.assertEqual(mod.curve_pwm(99, curve), 255)

    def test_temp_color(self):
        stops = [[45, "000000"], [55, "FFFFFF"]]
        self.assertEqual(mod.temp_color(40, stops), (0, 0, 0))
        self.assertEqual(mod.temp_color(50, stops), (128, 128, 128))
        self.assertEqual(mod.temp_color(60, stops), (255, 255, 255))

    def test_hex(self):
        self.assertEqual(mod.hex_to_rgb("#FF8000"), (255, 128, 0))
        self.assertEqual(mod.rgb_to_hex((255, 128, 0)), "FF8000")
        self.assertRaises(ValueError, mod.hex_to_rgb, "GGGGGG")

    def test_effects_nonempty(self):
        r = make_reactive()
        n = 120
        for fx in ("static", "breathe", "rainbow", "wave", "comet", "visor"):
            out = r._effect_strip(fx, 1.3, 55.0, True, 1.0, n)
            self.assertEqual(len(out), n, fx)
            self.assertTrue(any(max(c) > 0 for c in out), fx)
        off = r._effect_strip("off", 1.3, 55.0, True, 1.0, n)
        self.assertTrue(all(c == (0, 0, 0) for c in off))
        for fx in ("static", "breathe", "rainbow", "wave", "comet"):
            c = r._effect_ring(fx, 1.3, 55.0, 0.8, 16)
            self.assertEqual(len(c), 16, fx)
            self.assertTrue(any(max(x) > 0 for x in c), fx)
        off_ring = r._effect_ring("off", 1.3, 55.0, 0.8, 16)
        self.assertTrue(all(x == (0, 0, 0) for x in off_ring))
        rb = r._effect_ring("rainbow", 1.3, 55.0, 1.0, 16)
        self.assertGreater(len(set(rb)), 4)

    def test_ring_comet_moves(self):
        r = make_reactive()
        r.phase_move = 0.0
        a = r._effect_ring("comet", 0.0, 55.0, 1.0, 16)
        r.phase_move = 5.0
        b = r._effect_ring("comet", 0.0, 55.0, 1.0, 16)
        self.assertNotEqual(a, b)

    def test_comet_moves(self):
        r = make_reactive()
        r.phase_move = 0.0
        a = r._effect_strip("comet", 0.0, 55.0, True, 1.0, 120)
        r.phase_move = 30.0
        b = r._effect_strip("comet", 0.0, 55.0, True, 1.0, 120)
        self.assertNotEqual(a, b)

    def test_frame_colors(self):
        r = make_reactive()
        colors, ring_colors_now = r.frame_colors(1.0, 0.1)
        sizes = r.cfg["openrgb"]["zone_sizes"]
        sl, rl = int(r.cfg["strip"]["leds"]), int(r.cfg["rings"]["leds"])
        self.assertEqual(len(colors), sum(sizes))
        self.assertEqual(sizes[2], sl)
        self.assertEqual(sizes[3], rl)
        self.assertEqual(len(r.preview_strip), sl)
        self.assertEqual(r.preview_rings, [mod.rgb_to_hex(c) for c in ring_colors_now])
        # leading zones (mainboard + unused header 1) stay black
        start = sizes[0] + sizes[1]
        self.assertTrue(all(c == (0, 0, 0) for c in colors[:start]))
        strip_colors = colors[start:start + sl]
        self.assertEqual([mod.rgb_to_hex(c) for c in strip_colors], r.preview_strip)
        self.assertTrue(any(max(c) > 0 for c in strip_colors))
        ring_colors = colors[start + sl:]
        self.assertEqual(len(ring_colors), rl)
        self.assertEqual(ring_colors, ring_colors_now)


if __name__ == "__main__":
    unittest.main(verbosity=2)
