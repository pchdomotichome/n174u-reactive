#!/usr/bin/env python3
"""P0 checks: config validation, manual_flag confinement, concurrent update_config."""
import copy
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
BASE = json.loads((ROOT / "config.json").read_text())


class ValidateTest(unittest.TestCase):
    def good(self):
        return copy.deepcopy(BASE)

    def test_valid_and_normalized(self):
        c = self.good()
        c["manual_flag"] = "/tmp/evil"
        out = mod.validate_config(c)
        self.assertNotIn("manual_flag", out)
        self.assertEqual(out["openrgb"]["zone_sizes"], [1, 0, 46, 16])
        self.assertEqual(out["strip"]["leds"], 46)
        self.assertEqual(out["rings"]["leds"], 16)

    def test_rejects_garbage(self):
        cases = []

        def case(name, fn):
            c = self.good()
            fn(c)
            cases.append((name, c))

        case("NaN brightness", lambda c: c["strip"].__setitem__("idle_brightness", float("nan")))
        case("Inf fps", lambda c: c.__setitem__("fps", float("inf")))
        case("string fps", lambda c: c.__setitem__("fps", "10"))
        case("bool fps", lambda c: c.__setitem__("fps", True))
        case("fractional fps", lambda c: c.__setitem__("fps", 10.5))
        case("missing section", lambda c: c.pop("fans"))
        case("bad color", lambda c: c["gpu_leds"].__setitem__("free_color", "ZZ0000"))
        case("bad stop order", lambda c: c["heat_stops"].reverse())
        case("duplicate stop", lambda c: c.__setitem__("heat_stops", [[50, "000000"], [50, "FFFFFF"]]))
        case("strip/zone mismatch", lambda c: c["strip"].__setitem__("leds", 45))
        case("rings/zone mismatch", lambda c: c["rings"].__setitem__("leds", 15))
        case("u_segments sum", lambda c: c["strip"].__setitem__("u_segments", [17, 12, 16]))
        case("bad effect", lambda c: c["effects"].__setitem__("strip_active", "nope"))
        case("negative brightness", lambda c: c["rings"].__setitem__("brightness_idle", -0.1))
        case("pwm out of range", lambda c: c["fans"].__setitem__("curve", [[50, 60], [60, 300]]))
        case("same fan channels", lambda c: c["fans"].__setitem__("cpu_pwm", c["fans"]["case_pwm"]))
        case("zone size negative", lambda c: c["openrgb"].__setitem__("zone_sizes", [1, 0, 46, -1]))
        for name, c in cases:
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    mod.validate_config(c)

    def test_not_object(self):
        with self.assertRaises(ValueError):
            mod.validate_config([])
        with self.assertRaises(ValueError):
            mod.validate_config("x")


class UpdateConfigTest(unittest.TestCase):
    def test_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as td:
            r = mod.Reactive.__new__(mod.Reactive)
            r.cfg = mod.validate_config(BASE)
            r.cfg_path = os.path.join(td, "config.json")
            r.cfg_lock = threading.RLock()
            r.reconnect_requested = False

            class Client:
                host, port = "127.0.0.1", 6742

            class Worker:
                def update_endpoint(self, host, port):
                    pass

            r.orclient, r.gpu_worker = Client(), Worker()
            errors, oks = [], []
            lock = threading.Lock()

            def writer(i):
                c = copy.deepcopy(BASE)
                c["fps"] = 5 + (i % 20)
                ok, err = r.update_config(c)
                with lock:
                    oks.append(ok)
                    if err:
                        errors.append(err)

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(oks), 8)
            self.assertTrue(all(oks), errors)
            on_disk = json.loads(Path(r.cfg_path).read_text())
            self.assertEqual(on_disk, r.cfg)

    def test_rejected_config_keeps_old(self):
        with tempfile.TemporaryDirectory() as td:
            r = mod.Reactive.__new__(mod.Reactive)
            r.cfg = mod.validate_config(BASE)
            r.cfg_path = os.path.join(td, "config.json")
            r.cfg_lock = threading.RLock()
            r.reconnect_requested = False

            class Client:
                host, port = "127.0.0.1", 6742

            class Worker:
                def update_endpoint(self, host, port):
                    pass

            r.orclient, r.gpu_worker = Client(), Worker()
            before = copy.deepcopy(r.cfg)
            bad = copy.deepcopy(BASE)
            bad["strip"]["idle_brightness"] = float("nan")
            ok, err = r.update_config(bad)
            self.assertFalse(ok)
            self.assertIsNotNone(err)
            self.assertEqual(r.cfg, before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
