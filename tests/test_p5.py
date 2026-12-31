#!/usr/bin/env python3
"""P5 checks: profile schedules validation, time windows and apply/restore transitions."""
import copy
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("n174u_reactive", ROOT / "n174u-reactive.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
BASE = json.loads((ROOT / "config.json").read_text())


class SchedulesTest(unittest.TestCase):
    def make(self, td):
        r = mod.Reactive.__new__(mod.Reactive)
        r.cfg = mod.validate_config(copy.deepcopy(BASE))
        r.cfg_path = os.path.join(td, "config.json")
        r.profiles_dir = os.path.join(td, "profiles")
        r.schedules_path = os.path.join(td, "schedules.json")
        r.sched_base_path = os.path.join(td, "sched_base.json")
        r.cfg_lock = threading.RLock()
        r.reconnect_requested = False
        r.last_requires_restart = []
        r.sched_active = None
        r.sched_failed = None
        r.sched_base_config = None

        class Client:
            host, port = "127.0.0.1", 6742

        class Worker:
            def update_endpoint(self, host, port):
                pass

        r.orclient, r.gpu_worker = Client(), Worker()
        # main config on disk
        mod.save_config_file(r.cfg_path, r.cfg)
        prof = copy.deepcopy(BASE)
        prof["strip"]["idle_brightness"] = 0.1
        ok, err = r.save_profile("Noche", prof)
        assert ok, err
        return r

    def ts(self, y, mo, d, h, mi):
        return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))

    def test_validation(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            good = [{"name": "noche", "profile": "Noche", "start": "22:00", "end": "07:00",
                     "days": [0, 1, 2, 3, 4, 5, 6], "enabled": True}]
            ok, err = r.save_schedules(good)
            self.assertTrue(ok, err)
            self.assertEqual(len(r.get_schedules()), 1)
            bads = [
                "notalist",
                [{"name": "x", "profile": "Nope", "start": "22:00", "end": "07:00"}],
                [{"name": "x", "profile": "Noche", "start": "25:00", "end": "07:00"}],
                [{"name": "x", "profile": "Noche", "start": "10:00", "end": "10:00"}],
                [{"name": "x", "profile": "Noche", "start": "22:00", "end": "07:00", "days": []}],
                [{"name": "x", "profile": "Noche", "start": "22:00", "end": "07:00", "days": [7]}],
                [{"name": "x", "profile": "Noche", "start": "22:00", "end": "07:00", "enabled": "yes"}],
                [{"name": "x", "profile": "Noche", "start": "22:00", "end": "07:00"},
                 {"name": "x", "profile": "Noche", "start": "10:00", "end": "11:00"}],
            ]
            for bad in bads:
                ok, err = r.save_schedules(bad)
                self.assertFalse(ok, bad)

    def test_active_windows(self):
        day_rule = {"name": "d", "profile": "Noche", "start": "09:00", "end": "17:00", "days": [0]}
        night_rule = {"name": "n", "profile": "Noche", "start": "22:00", "end": "07:00", "days": [0]}
        def lt(wday, h, m):
            return time.struct_time((2026, 1, 5, h, m, 0, wday, 1, 0))
        self.assertTrue(mod.Reactive._schedule_active_at(day_rule, lt(0, 10, 0)))
        self.assertFalse(mod.Reactive._schedule_active_at(day_rule, lt(1, 10, 0)))
        self.assertFalse(mod.Reactive._schedule_active_at(day_rule, lt(0, 17, 0)))
        self.assertTrue(mod.Reactive._schedule_active_at(night_rule, lt(0, 23, 0)))
        self.assertTrue(mod.Reactive._schedule_active_at(night_rule, lt(1, 3, 0)))
        self.assertFalse(mod.Reactive._schedule_active_at(night_rule, lt(1, 8, 0)))
        self.assertFalse(mod.Reactive._schedule_active_at(night_rule, lt(0, 21, 0)))

    def test_apply_and_restore(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            ok, err = r.save_schedules([{"name": "dia", "profile": "Noche",
                                         "start": "09:00", "end": "17:00"}])
            self.assertTrue(ok, err)
            base = r.cfg["strip"]["idle_brightness"]
            t_in = self.ts(2026, 1, 5, 10, 0)   # Monday 10:00
            t_out = self.ts(2026, 1, 5, 18, 0)
            r.check_scheduler(now=t_in)
            self.assertEqual(r.sched_active, "dia")
            self.assertEqual(r.cfg["strip"]["idle_brightness"], 0.1)
            self.assertTrue(os.path.isfile(r.sched_base_path))
            # unchanged while still active
            r.check_scheduler(now=t_in + 60)
            self.assertEqual(r.sched_active, "dia")
            # after window: base config restored
            r.check_scheduler(now=t_out)
            self.assertIsNone(r.sched_active)
            self.assertEqual(r.cfg["strip"]["idle_brightness"], base)
            self.assertFalse(os.path.isfile(r.sched_base_path))

    def test_manual_edit_during_schedule_updates_base(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.make(td)
            ok, err = r.save_schedules([{"name": "dia", "profile": "Noche",
                                         "start": "09:00", "end": "17:00"}])
            self.assertTrue(ok, err)
            t_in = self.ts(2026, 1, 5, 10, 0)
            t_out = self.ts(2026, 1, 5, 18, 0)
            r.check_scheduler(now=t_in)
            self.assertEqual(r.cfg["strip"]["idle_brightness"], 0.1)
            manual = copy.deepcopy(r.cfg)
            manual["strip"]["idle_brightness"] = 0.4
            ok, err = r.update_config(manual)
            self.assertTrue(ok, err)
            r.check_scheduler(now=t_out)
            self.assertIsNone(r.sched_active)
            self.assertEqual(r.cfg["strip"]["idle_brightness"], 0.4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
