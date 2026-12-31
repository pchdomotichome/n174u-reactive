#!/usr/bin/env python3
"""P4 checks: independent fan watchdog freshness/restore logic."""
import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("fan_watchdog", ROOT / "fan_watchdog.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.hb = os.path.join(self.td.name, "heartbeat")
        self.state = os.path.join(self.td.name, "watchdog.state")
        self.now = 1_800_000_000.0

    def tearDown(self):
        self.td.cleanup()

    def write_hb(self, age):
        Path(self.hb).write_text("x\n")
        t = self.now - age
        os.utime(self.hb, (t, t))

    def run_check(self, fake_run):
        out = io.StringIO()
        with mock.patch.object(mod.subprocess, "run", fake_run), contextlib.redirect_stdout(out):
            rc = mod.check_once(now=self.now, hb_path=self.hb, state_path=self.state,
                                restore_sh="/tmp/restore_fans.sh", stale_s=20.0)
        return rc, out.getvalue()

    def test_fresh_does_nothing(self):
        self.write_hb(2)
        fake = mock.Mock(return_value=mock.Mock(returncode=0))
        rc, out = self.run_check(fake)
        self.assertEqual(rc, 0)
        fake.assert_not_called()
        self.assertEqual(Path(self.state).read_text().strip(), "ok")
        self.assertEqual(out, "")

    def test_stale_restores_and_logs_once(self):
        self.write_hb(60)
        fake = mock.Mock(return_value=mock.Mock(returncode=0))
        rc, out = self.run_check(fake)
        self.assertEqual(rc, 0)
        fake.assert_called_once_with(["sh", "/tmp/restore_fans.sh"], timeout=5, check=False)
        self.assertIn("vencido", out)
        self.assertEqual(Path(self.state).read_text().strip(), "stale")
        # second stale run restores again but does not duplicate the log line
        rc, out2 = self.run_check(fake)
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(out2, "")

    def test_missing_heartbeat_restores(self):
        fake = mock.Mock(return_value=mock.Mock(returncode=0))
        rc, out = self.run_check(fake)
        self.assertEqual(rc, 0)
        fake.assert_called_once()
        self.assertIn("ausente", out)

    def test_recovery_logs(self):
        self.write_hb(60)
        fake = mock.Mock(return_value=mock.Mock(returncode=0))
        self.run_check(fake)
        self.write_hb(1)
        rc, out = self.run_check(fake)
        self.assertEqual(rc, 0)
        self.assertIn("recuperado", out)
        self.assertEqual(Path(self.state).read_text().strip(), "ok")

    def test_restore_failure_logged(self):
        self.write_hb(60)
        fake = mock.Mock(return_value=mock.Mock(returncode=2))
        rc, out = self.run_check(fake)
        self.assertEqual(rc, 0)
        self.assertIn("rc=2", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
