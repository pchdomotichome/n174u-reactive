#!/usr/bin/env python3
"""P3 checks: profiles save/list/load/delete, name validation and atomic apply."""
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


class ProfilesTest(unittest.TestCase):
    def make(self, td):
        r = mod.Reactive.__new__(mod.Reactive)
        r.cfg = mod.validate_config(copy.deepcopy(BASE))
        r.cfg_path = os.path.join(td, "config.json")
        r.profiles_dir = os.path.join(td, "profiles")
        r.cfg_lock = threading.RLock()
        r.reconnect_requested = False
        r.last_requires_restart = []

        class Client:
            host, port = "127.0.0.1", 6742

        class Worker:
            def update_endpoint(self, host, port):
                pass

        r.orclient, r.gpu_worker = Client(), Worker()
        return r

    def test_invalid_names(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            for name in ("", "  ", "../evil", "a/b", "a\\b", ".hidden", "x" * 41, "bad*name", "bad\nname", None, 3):
                ok, err = r.save_profile(name, BASE)
                self.assertFalse(ok, repr(name))
                self.assertTrue(err)

    def test_save_list_load_delete(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            self.assertEqual(r.list_profiles(), [])
            prof = copy.deepcopy(BASE)
            prof["strip"]["idle_brightness"] = 0.12
            prof["effects"]["strip_active"] = "visor"
            ok, err = r.save_profile("Noche suave", prof)
            self.assertTrue(ok, err)
            self.assertEqual(r.list_profiles(), ["Noche suave"])
            self.assertTrue(os.path.isfile(os.path.join(r.profiles_dir, "Noche suave.json")))
            # saving a profile does not change the main config
            self.assertNotEqual(r.cfg["strip"]["idle_brightness"], 0.12)

            ok, err = r.load_profile("Noche suave")
            self.assertTrue(ok, err)
            self.assertEqual(r.cfg["strip"]["idle_brightness"], 0.12)
            self.assertEqual(r.cfg["effects"]["strip_active"], "visor")
            on_disk = json.loads(Path(r.cfg_path).read_text())
            self.assertEqual(on_disk, r.cfg)

            ok, err = r.delete_profile("Noche suave")
            self.assertTrue(ok, err)
            self.assertEqual(r.list_profiles(), [])
            ok, err = r.delete_profile("Noche suave")
            self.assertFalse(ok)
            ok, err = r.load_profile("Noche suave")
            self.assertFalse(ok)

    def test_invalid_profile_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            bad = copy.deepcopy(BASE)
            bad["strip"]["idle_brightness"] = float("nan")
            ok, err = r.save_profile("bad", bad)
            self.assertFalse(ok)
            self.assertEqual(r.list_profiles(), [])
            # corrupt JSON on disk is rejected on load and main config unchanged
            os.makedirs(r.profiles_dir, exist_ok=True)
            Path(r.profiles_dir, "roto.json").write_text("{not json")
            before = copy.deepcopy(r.cfg)
            ok, err = r.load_profile("roto")
            self.assertFalse(ok)
            self.assertEqual(r.cfg, before)

    def test_requires_restart_flag_for_zone_sizes_profile(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            prof = copy.deepcopy(BASE)
            prof["web"]["port"] = 8091
            ok, err = r.save_profile("otro_puerto", prof)
            self.assertTrue(ok, err)
            ok, err = r.load_profile("otro_puerto")
            self.assertTrue(ok, err)
            self.assertTrue(any("web" in x for x in r.last_requires_restart))


if __name__ == "__main__":
    unittest.main(verbosity=2)
