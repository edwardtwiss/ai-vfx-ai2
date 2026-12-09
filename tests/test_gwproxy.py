import base64
import hmac
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai2_server as ai2  # noqa: E402
import gwproxy  # noqa: E402


class FakeGateway:
    """Records requests and replies from a per-(method, path) table."""

    def __init__(self):
        self.requests = []
        self.table = {}

    def add(self, method, path, status, body, ctype="application/json"):
        self.table[(method, path)] = (status, body, ctype)


class FakeGatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        path = self.path.split("?", 1)[0].lstrip("/")
        self.server.gateway.requests.append({
            "method": self.command,
            "path": path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })
        entry = self.server.gateway.table.get((self.command, path))
        status, resp_body, ctype = entry if entry else (200, b"{}", "application/json")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        self.wfile.write(resp_body)

    do_GET = do_POST = do_PUT = do_DELETE = _handle


class GwProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        key = b"k" * 32
        (tmp / "session.key").write_bytes(key)
        expires = str(int(time.time()) + 600)
        sig = hmac.new(key, f"edward|{expires}".encode(), "sha256").hexdigest()
        cls.cookie = "hlc_session=" + base64.urlsafe_b64encode(f"edward|{expires}|{sig}".encode()).decode()
        cls.session_key = str(tmp / "session.key")

        cls.gateway = FakeGateway()
        cls.gw_server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGatewayHandler)
        cls.gw_server.gateway = cls.gateway
        cls.gw_base = f"http://127.0.0.1:{cls.gw_server.server_address[1]}"
        threading.Thread(target=cls.gw_server.serve_forever, daemon=True).start()

        cls._write_config({"gateway_ui_url": cls.gw_base})

        ai2.DATA_DIR = tmp
        store = ai2.Store(tmp / "t.sqlite3")
        cls.server = ai2.make_server(store, ai2.Models(), port=0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.gw_server.shutdown()
        cls.gw_server.server_close()
        cls.tmp.cleanup()

    @classmethod
    def _write_config(cls, extra=None):
        cfg = {"dashboard_session_key": cls.session_key}
        cfg.update(extra or {})
        ai2.CONFIG_PATH = Path(cls.tmp.name) / "config.json"
        ai2.CONFIG_PATH.write_text(json.dumps(cfg))

    def setUp(self):
        self.gateway.requests = []
        self.gateway.table = {}

    def call(self, path, body=None, ident="me@x", cookie=True, header=True, method=None):
        h = {"Content-Type": "application/json"}
        if ident:
            h["Tailscale-User-Login"] = ident
        if cookie:
            h["Cookie"] = self.cookie
        if header:
            h["X-AI2-Request"] = "1"
        data = json.dumps(body).encode() if body is not None else None
        m = method or ("POST" if body is not None else "GET")
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=m)
        try:
            with urllib.request.urlopen(req) as r:
                ct = r.headers.get("Content-Type", "")
                return r.status, json.loads(r.read()) if "json" in ct else r.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_gw_rejects_off_list(self):
        self.assertFalse(gwproxy.match("GET", "internal/stop"))
        self.assertFalse(gwproxy.match("POST", "api/tasks/x/cancel"))
        self.assertFalse(gwproxy.match("GET", "api/tasks/../internal/stop"))
        self.assertFalse(gwproxy.match("GET", "api/tasks/%2e%2e"))
        self.assertFalse(gwproxy.match("DELETE", "api/tasks/x"))
        self.assertTrue(gwproxy.match("GET", "api/workspace"))
        self.assertTrue(gwproxy.match("POST", "api/tasks/t1/approve"))
        self.assertTrue(gwproxy.match("PUT", "api/preferences/reporting-level"))

        code, _ = self.call("/api/gw/internal/stop")
        self.assertEqual(code, 404)
        self.assertEqual(self.gateway.requests, [])

    def test_gw_forwards_identity_and_guard(self):
        self.gateway.add("POST", "api/tasks/t1/approve", 200, b'{"ok":true}')
        code, _ = self.call("/api/gw/api/tasks/t1/approve", {"approve": True})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.gateway.requests), 1)
        req = self.gateway.requests[0]
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["path"], "api/tasks/t1/approve")
        self.assertEqual(req["headers"].get("tailscale-user-login"), "me@x")
        self.assertEqual(req["headers"].get("cookie"), self.cookie)
        self.assertEqual(req["headers"].get("x-gateway-request"), "1")
        self.assertNotIn("x-ai2-request", req["headers"])
        self.assertEqual(json.loads(req["body"]), {"approve": True})

    def test_gw_passes_409_through(self):
        self.gateway.add("POST", "api/tasks/t1/approve", 409, b'{"accepted":false}')
        code, body = self.call("/api/gw/api/tasks/t1/approve", {})
        self.assertEqual(code, 409)
        self.assertEqual(body, {"accepted": False})

    def test_gw_upstream_down_returns_502(self):
        with self.assertRaises(gwproxy.GatewayUnavailable):
            gwproxy.forward("GET", "api/workspace", {}, None, base="http://127.0.0.1:1", timeout=1)
        self._write_config({"gateway_ui_url": "http://127.0.0.1:1"})
        try:
            code, body = self.call("/api/gw/api/workspace")
            self.assertEqual(code, 502)
            self.assertEqual(body, {"error": "Gateway unavailable"})
        finally:
            self._write_config({"gateway_ui_url": self.gw_base})

    def test_gw_requires_ai2_auth(self):
        code, _ = self.call("/api/gw/api/workspace", ident="")
        self.assertEqual(code, 403)
        self.assertEqual(self.gateway.requests, [])


if __name__ == "__main__":
    unittest.main()
