#!/usr/bin/env python3
"""P7 checks: optional WebUI token (Basic/Bearer) and bind config validation."""
import base64
import copy
import http.client
import http.server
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


class FakeDaemon:
    def __init__(self, token):
        self._token = token

    def auth_token(self):
        return self._token

    def get_state(self):
        return {"ok": True, "state": "fake"}


class AuthHttpTest(unittest.TestCase):
    def start(self, token):
        self.td = tempfile.TemporaryDirectory()
        self.srv = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            type("Handler", (mod.ApiHandler,), {"daemon": FakeDaemon(token), "web_dir": self.td.name}))
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
        finally:
            self.td.cleanup()

    def req(self, method, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            c.request(method, path, headers=headers or {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_token_required(self):
        self.start("s3cret-token")
        status, hdrs, body = self.req("GET", "/api/state")
        self.assertEqual(status, 401)
        self.assertIn("Basic", hdrs.get("WWW-Authenticate", ""))
        self.assertFalse(json.loads(body)["ok"])

        status, _, body = self.req("GET", "/api/state", {"Authorization": "Bearer s3cret-token"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

        basic = base64.b64encode(b"admin:s3cret-token").decode()
        status, _, _ = self.req("GET", "/api/state", {"Authorization": "Basic " + basic})
        self.assertEqual(status, 200)

        status, _, _ = self.req("GET", "/api/state", {"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)

        # POST also rejected before body handling
        status, _, _ = self.req("POST", "/api/manual", {"Content-Type": "application/json"})
        self.assertEqual(status, 401)

    def test_no_token_is_open(self):
        self.start(None)
        status, _, body = self.req("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])


class TokenFileTest(unittest.TestCase):
    def test_reads_token_file(self):
        with tempfile.TemporaryDirectory() as td:
            r = mod.Reactive.__new__(mod.Reactive)
            r.token_path = os.path.join(td, "web.token")
            self.assertIsNone(r.auth_token())
            Path(r.token_path).write_text("  abc123  \n")
            self.assertEqual(r.auth_token(), "abc123")
            Path(r.token_path).write_text("\n")
            self.assertIsNone(r.auth_token())

    def test_bind_config_validation(self):
        c = copy.deepcopy(BASE)
        c["web"]["host"] = "127.0.0.1"
        out = mod.validate_config(c)
        self.assertEqual(out["web"]["host"], "127.0.0.1")
        c["web"]["host"] = ""
        with self.assertRaises(ValueError):
            mod.validate_config(c)


if __name__ == "__main__":
    unittest.main(verbosity=2)
