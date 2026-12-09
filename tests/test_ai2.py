import base64
import hmac
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai2_server as ai2  # noqa: E402


class FakeModels(ai2.Models):
    def available(self):
        return {"deepseek": True, "openrouter": False, "models": ai2.DEEPSEEK_MODELS}

    def resolve(self, model, cfg):
        return model

    def chat(self, model, messages, cfg, store, tools=None, projected_spend=0.0):
        self.last = messages
        self.last_tools = tools
        if "fail" in messages[-1]["content"]:
            raise ai2.ProviderError("HTTP 402: Insufficient balance")
        return {"text": "Render finished.\n**SPEAK:** Your wedge is done.", "prompt_tokens": 10,
                "completion_tokens": 5, "cost_usd": None, "tool_calls": [], "assistant_message": {"role": "assistant", "content": "Render finished."}}


class ToolModels(FakeModels):
    def chat(self, model, messages, cfg, store, tools=None, projected_spend=0.0):
        self.last = messages
        self.last_tools = tools
        if not any(message.get("role") == "tool" for message in messages):
            return {"text": "", "prompt_tokens": 8, "completion_tokens": 3, "cost_usd": None,
                    "tool_calls": [{"id": "call-status", "type": "function", "function": {"name": "get_system_status", "arguments": "{}"}}],
                    "assistant_message": {"role": "assistant", "content": None,
                        "tool_calls": [{"id": "call-status", "type": "function", "function": {"name": "get_system_status", "arguments": "{}"}}]}}
        self.assert_tool_result = messages[-1]["content"]
        return {"text": "GEM12 gateway is available.", "prompt_tokens": 12, "completion_tokens": 7,
                "cost_usd": None, "tool_calls": [], "assistant_message": {"role": "assistant", "content": "GEM12 gateway is available."}}


class FakeNotifier(ai2.Notifier):
    sent: list

    def notify(self, payload, important):
        self.sent = getattr(self, "sent", [])
        self.sent.append((payload, important))
        return 1


class WebPushTest(unittest.TestCase):
    def test_encrypt_roundtrip(self):
        # Decrypt as the browser would (RFC 8291) to prove the payload format is right.
        import os
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import webpush as wp
        ua = ec.generate_private_key(ec.SECP256R1())
        ua_pub, auth = wp._raw_public(ua), os.urandom(16)
        body = wp.encrypt(b'{"x":1}', wp.b64u(ua_pub), wp.b64u(auth))
        salt, idlen = body[:16], body[20]
        as_pub = body[21:21 + idlen]
        shared = ua.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        ikm = wp._hmac(wp._hmac(auth, shared), b"WebPush: info\x00" + ua_pub + as_pub + b"\x01")
        prk = wp._hmac(salt, ikm)
        cek = wp._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = wp._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        self.assertEqual(AESGCM(cek).decrypt(nonce, body[21 + idlen:], None), b'{"x":1}\x02')

    def test_vapid_header(self):
        import webpush as wp
        with tempfile.TemporaryDirectory() as d:
            v = wp.Vapid(Path(d) / "k.pem", "mailto:a@example.com")
            h = v.auth_header("https://web.push.apple.com/xyz")
            self.assertTrue(h.startswith("vapid t=") and h.endswith("k=" + v.public_b64))
            self.assertEqual(wp.Vapid(Path(d) / "k.pem", "x").public_b64, v.public_b64)


class Ai2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        key = b"k" * 32
        (tmp / "session.key").write_bytes(key)
        expires = str(int(time.time()) + 600)
        sig = hmac.new(key, f"edward|{expires}".encode(), "sha256").hexdigest()
        cls.cookie = "hlc_session=" + base64.urlsafe_b64encode(f"edward|{expires}|{sig}".encode()).decode()
        ai2.CONFIG_PATH = tmp / "config.json"
        ai2.CONFIG_PATH.write_text(json.dumps({"dashboard_session_key": str(tmp / "session.key")}))
        cls.models = FakeModels()
        ai2.DATA_DIR = tmp
        store = ai2.Store(tmp / "t.sqlite3")
        cls.notifier = FakeNotifier(store)
        cls.server = ai2.make_server(store, cls.models, port=0, notifier=cls.notifier)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def call(self, path, body=None, ident="me@x", cookie=True, header=True):
        h = {"Content-Type": "application/json"}
        if ident:
            h["Tailscale-User-Login"] = ident
        if cookie:
            h["Cookie"] = self.cookie
        if header:
            h["X-AI2-Request"] = "1"
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=h, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read()) if "json" in r.headers["Content-Type"] else r.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_auth(self):
        self.assertEqual(self.call("/api/status", ident="")[0], 403)
        self.assertEqual(self.call("/api/status", cookie=False)[0], 401)
        self.assertEqual(self.call("/api/conversations", {}, header=False)[0], 403)
        self.assertEqual(self.call("/api/status")[0], 200)

    def test_page(self):
        code, body = self.call("/")
        self.assertEqual(code, 200)
        self.assertIn(b"<title>GEM12 AI2</title>", body)

    def test_chat_flow_and_speak(self):
        code, conv = self.call("/api/conversations", {})
        self.assertEqual(code, 201)
        self.assertEqual(conv["model"], "deepseek:deepseek-chat")
        cid = conv["id"]
        code, c = self.call(f"/api/conversations/{cid}/messages", {"content": "Is the wedge done?"})
        self.assertEqual(code, 202)
        reply = self.wait(cid)
        self.assertEqual(reply["content"], "Render finished.")
        self.assertEqual(reply["speak"], "Your wedge is done.")
        self.assertEqual(self.call(f"/api/conversations/{cid}")[1]["title"], "Is the wedge done?")
        self.assertEqual(self.models.last[0]["role"], "system")
        self.assertEqual(self.notifier.sent[-1][0]["body"], "Your wedge is done.")
        self.assertTrue(self.notifier.sent[-1][1])
        self.assertIn(f"read={reply['id']}", self.notifier.sent[-1][0]["url"])
        self.call(f"/api/conversations/{cid}/messages", {"content": "please fail"})
        reply = self.wait(cid)
        self.assertEqual(reply["role"], "error")
        self.assertIn("402", reply["content"])
        # Errors are not sent back to the model as history.
        self.call(f"/api/conversations/{cid}/messages", {"content": "again"})
        self.wait(cid)
        self.assertEqual([m["role"] for m in self.models.last], ["system", "user", "assistant", "user", "user"])

    def test_orchestration_toggle_and_tool_handoff(self):
        from unittest.mock import patch
        models = self.__class__.models
        tool_model = ToolModels()
        models.chat = tool_model.chat
        tool_defs = [{"type": "function", "function": {
            "name": "get_system_status", "description": "read status", "parameters": {"type": "object", "properties": {}}}}]
        with patch.object(ai2, "mcp_list_tools", return_value=tool_defs), \
             patch.object(ai2, "mcp_call", return_value='{"host":"GEM12","scope":"read only"}'):
            code, gateway = self.call("/api/orchestration/status")
            self.assertEqual(code, 200)
            self.assertTrue(gateway["available"])
            self.assertTrue(gateway["task_approval_required"])
            code, conv = self.call("/api/conversations", {})
            self.assertEqual(code, 201)
            self.assertEqual(conv["orchestration_enabled"], 0)
            cid = conv["id"]
            code, conv = self.call(f"/api/conversations/{cid}/orchestration", {"enabled": True})
            self.assertEqual(code, 200)
            self.assertEqual(conv["orchestration_enabled"], 1)
            code, _ = self.call(f"/api/conversations/{cid}/messages", {"content": "Check gateway status"})
            self.assertEqual(code, 202)
            reply = self.wait(cid)
            self.assertEqual(reply["role"], "assistant")
            self.assertEqual(reply["content"], "GEM12 gateway is available.")
            self.assertEqual(tool_model.last_tools[0]["function"]["name"], "get_system_status")
            self.assertIn('"host":"GEM12"', tool_model.assert_tool_result)
        del models.chat

    def wait(self, cid):
        for _ in range(100):
            c = self.call(f"/api/conversations/{cid}")[1]
            if not c["pending"]:
                return c["messages"][-1]
            time.sleep(0.02)
        self.fail("reply never arrived")

    def test_push_subscribe_validation(self):
        self.assertEqual(self.call("/api/push/subscribe", {"subscription": {"endpoint": "http://x"}})[0], 400)
        sub = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "p", "auth": "a"}}
        self.assertEqual(self.call("/api/push/subscribe", {"subscription": sub, "mode": "important"})[0], 200)
        self.assertEqual(self.call("/api/push/key")[0], 200)

    def test_split_speak(self):
        self.assertEqual(ai2.split_speak("hi"), ("hi", None))
        self.assertEqual(ai2.split_speak("a\nSPEAK: b"), ("a", "b"))


if __name__ == "__main__":
    unittest.main()
