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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai2_server as ai2  # noqa: E402


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20


class FakeModels(ai2.Models):
    def available(self):
        return {"deepseek": True, "openrouter": True,
                "models": ai2.DEEPSEEK_MODELS + [{"id": "openrouter:x/vision-1",
                                                  "name": "Vision 1", "provider": "openrouter"}]}

    def resolve(self, model, cfg):
        return model

    def supports_images(self, model):
        return "vision" in model

    def default_vision_model(self, cfg):
        return "openrouter:x/vision-1"

    def chat(self, model, messages, cfg, store, tools=None, projected_spend=0.0):
        self.last = messages
        return {"text": "ok", "prompt_tokens": 1, "completion_tokens": 1, "cost_usd": None,
                "tool_calls": [], "assistant_message": {"role": "assistant", "content": "ok"}}


class FakeNotifier(ai2.Notifier):
    def notify(self, payload, important):
        return 0


class ImageTest(unittest.TestCase):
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
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers=h,
                                     method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req) as r:
                ct = r.headers.get("Content-Type", "")
                if "json" in ct:
                    return r.status, json.loads(r.read()), r.headers
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            ct = e.headers.get("Content-Type", "")
            if "json" in ct:
                return e.code, json.loads(e.read()), e.headers
            return e.code, e.read(), e.headers

    def new_conv(self, model="openrouter:x/vision-1"):
        code, conv, _ = self.call("/api/conversations", {"model": model})
        self.assertEqual(code, 201)
        return conv["id"]

    def wait(self, cid):
        for _ in range(100):
            c = self.call(f"/api/conversations/{cid}")[1]
            if not c["pending"]:
                return c["messages"][-1]
            time.sleep(0.02)
        self.fail("reply never arrived")

    def b64(self, data):
        return base64.b64encode(data).decode()

    def test_image_message_stored_and_served(self):
        cid = self.new_conv()
        code, conv, _ = self.call(f"/api/conversations/{cid}/messages",
                                  {"content": "look", "images": [{"mime": "image/png", "base64": self.b64(PNG)}]})
        self.assertEqual(code, 202)
        user = [m for m in conv["messages"] if m["role"] == "user"][0]
        self.assertEqual([a["mime"] for a in user["attachments"]], ["image/png"])
        aid = user["attachments"][0]["id"]
        code, data, headers = self.call(f"/api/attachments/{aid}")
        self.assertEqual(code, 200)
        self.assertEqual(data, PNG)
        self.assertEqual(headers.get("Content-Type"), "image/png")
        self.assertEqual(headers.get("Cache-Control"), "private, max-age=86400")
        self.wait(cid)
        user_content = [m for m in self.models.last if m["role"] == "user"][-1]["content"]
        self.assertIsInstance(user_content, list)
        image_part = [p for p in user_content if p.get("type") == "image_url"][0]
        self.assertTrue(image_part["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_image_to_text_model_rejected(self):
        cid = self.new_conv(model="deepseek:deepseek-chat")
        code, body, _ = self.call(f"/api/conversations/{cid}/messages",
                                  {"content": "look", "images": [{"mime": "image/png", "base64": self.b64(PNG)}]})
        self.assertEqual(code, 400)
        self.assertEqual(body["code"], "model_cannot_see_images")
        self.assertIn("suggested_model", body)
        self.assertEqual(self.call(f"/api/conversations/{cid}")[1]["messages"], [])

    def test_rejects_non_image_bytes(self):
        cid = self.new_conv()
        code, _, _ = self.call(f"/api/conversations/{cid}/messages",
                               {"content": "look", "images": [{"mime": "image/jpeg", "base64": self.b64(b"hello")}]})
        self.assertEqual(code, 400)

    def test_limits(self):
        cid = self.new_conv()
        five = [{"mime": "image/png", "base64": self.b64(PNG)}] * 5
        code, _, _ = self.call(f"/api/conversations/{cid}/messages", {"content": "x", "images": five})
        self.assertEqual(code, 400)
        big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (3 * 1024 * 1024 + 10)
        code, _, _ = self.call(f"/api/conversations/{cid}/messages",
                               {"content": "x", "images": [{"mime": "image/png", "base64": self.b64(big)}]})
        self.assertEqual(code, 400)

    def test_history_keeps_last_two_image_turns(self):
        cid = self.new_conv()
        for i in (1, 2, 3):
            code, _, _ = self.call(f"/api/conversations/{cid}/messages",
                                   {"content": f"turn {i}", "images": [{"mime": "image/png", "base64": self.b64(PNG)}]})
            self.assertEqual(code, 202)
            self.wait(cid)
        user_msgs = [m for m in self.models.last if m["role"] == "user"]
        self.assertEqual(len(user_msgs), 3)
        self.assertEqual(user_msgs[0]["content"], "turn 1 [image: 1 attached earlier]")
        self.assertIsInstance(user_msgs[1]["content"], list)
        self.assertIsInstance(user_msgs[2]["content"], list)

    def test_attachment_requires_auth(self):
        code, _, _ = self.call("/api/attachments/" + "a" * 36, ident="")
        self.assertEqual(code, 403)
        code, _, _ = self.call("/api/attachments/" + "a" * 36)
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()


class VisionChoiceTest(unittest.TestCase):
    def test_vision_excludes_image_generators_and_default_is_cheapest_featured(self):
        m = ai2.Models()
        raw = [
            {"id": "google/gemini-image-gen", "name": "Image gen", "created": 3, "pricing": {"prompt": "0.000001", "completion": "0.00003"},
             "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image", "text"]}},
            {"id": "openai/gpt-big", "name": "Big", "created": 2, "pricing": {"prompt": "0.00001", "completion": "0.00004"},
             "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
            {"id": "openai/gpt-mini", "name": "Mini", "created": 1, "pricing": {"prompt": "0.0000002", "completion": "0.0000008"},
             "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
        ]
        orig = ai2.http_json
        ai2.http_json = lambda *a, **k: {"data": raw}
        try:
            self.assertFalse(m.supports_images("openrouter:google/gemini-image-gen"))
            self.assertTrue(m.supports_images("openrouter:openai/gpt-big"))
            self.assertEqual(m.default_vision_model({"vision_default_model": ""}), "openrouter:openai/gpt-mini")
            self.assertEqual(m.default_vision_model({"vision_default_model": "openrouter:openai/gpt-big"}), "openrouter:openai/gpt-big")
        finally:
            ai2.http_json = orig