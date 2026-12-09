# AI2 single phone hub: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `/ai2` the one iPhone app. It adds images to vision models, inline gateway approvals, and the same notification behaviour `/ai` has today.

**Architecture:** AI2 (`ai2_server.py`, stdlib `http.server`) gets a thin, allowlisted pass-through to the gateway UI on 127.0.0.1:8766. It forwards the user's own `Tailscale-User-Login` and `Cookie`, so the gateway keeps doing every authorisation and approval check. Images are downscaled in the browser, stored under `ai2\data\attachments`, and sent as OpenAI-style `image_url` content parts to vision-capable OpenRouter models. The UI stays one file (`static/index.html`).

**Tech Stack:** Python 3.13 stdlib (`http.server`, `sqlite3`, `urllib`), `unittest`, vanilla JS, and the existing `webpush.py`.

**Spec:** `C:\AI-VFX\ai2\docs\2026-12-10-ai2-single-phone-hub-design.md` (approved by the user 2026-12-10), plus the user's addition: **keep the `/ai` notification behaviour that works on the iPhone.**

## Global Constraints

- Bind stays `127.0.0.1:8767`. No new listeners, no firewall changes, and no edits under `C:\AI-VFX\gateway\` (Codex cutover in progress).
- Approvals happen only from a human tap that carries the user's request. Models, MCP and background threads never call approve, reject or decision endpoints.
- The pass-through allowlist (exact):
  - `GET api/workspace`, `GET api/tasks`, `GET api/tasks/<id>`, `GET api/codex/approvals`, `GET api/codex/threads`, `GET api/codex/threads/<id>`
  - `POST api/tasks/<id>/approve`, `POST api/tasks/<id>/reject`, `POST api/codex/approvals/<id>/decision`, `POST api/dispatches/<id>/approve`, `POST api/conversations/<id>/messages`, `POST api/conversations/<id>/dispatch`
  - `PUT api/preferences/reporting-level`
- A path segment `<id>` matches `[A-Za-z0-9_.:-]{1,128}`. Forwarded request headers are only `Tailscale-User-Login`, `Cookie` and `Content-Type`, plus `X-Gateway-Request: 1` on POST/PUT. The upstream timeout is 30 s.
- Images: at most 4 per message, JPEG/PNG/WebP only (checked by magic bytes), at most 3 MB each after decoding. The browser downscales to a **1600 px long edge, JPEG quality 0.85**. The message request body cap is 8 MB, and other routes keep 256 KB.
- In history, only the last **2** image-bearing user turns carry images. Older ones become `[image: <n> attached earlier]`.
- Notification rules are copied verbatim from `/ai`:
  - level 1: `failed, blocked, interrupted`
  - level 2: `awaiting_approval, completed, failed, blocked, interrupted`
  - level ≥3: `awaiting_approval, queued, running, sending, completed, failed, blocked, interrupted`
  - level 0 is off; the default is 2. The level is the **gateway's shared `reporting_level`**, so it's the same on every device.
- Never log or return API keys, cookies or image bytes in errors.

## Review Focus

1. **The gateway is down or restarting** (the cutover). Expectation: the approvals panel shows "Gateway unavailable", nothing crashes, and polling resumes. *Test in Task 1:* `test_gw_upstream_down_returns_502`.
2. **A double tap on Allow, or an approval already decided on `/ai`.** Expectation: the gateway's 409 passes through and the card says "Already decided". *Test in Task 1:* `test_gw_passes_409_through`.
3. **A HEIC or huge photo, or a non-image file renamed `.jpg`.** Expectation: the phone converts it to JPEG; the server rejects bad magic bytes with 400. *Test in Task 2:* `test_rejects_non_image_bytes`.
4. **Sending an image to DeepSeek.** Expectation: a 400 with `code: "model_cannot_see_images"` and a suggested model, and nothing is stored or charged. *Test in Task 2:* `test_image_to_text_model_rejected`.
5. **A path traversal or off-list path through `/api/gw/`** (`..`, `%2e%2e`, `api/tasks/x/cancel`, `internal/stop`). Expectation: 404 and nothing forwarded. *Test in Task 1:* `test_gw_rejects_off_list`.

---

### Task 0: Put AI2 under local git

**Files:** Create `C:\AI-VFX\ai2\.gitignore`.

- [ ] **Step 1:** `.gitignore` contains `data/`, `__pycache__/`, `*.pyc` and `config.json`.
- [ ] **Step 2:** `git init`, then `git add -A` and `git commit -m "chore: baseline AI2 as found 2026-12-10"`. Run `git status` and expect a clean tree.

### Task 1: Gateway pass-through

**Files:** Create `ai2/gwproxy.py`. Modify `ai2/ai2_server.py` (`do_GET`, `do_POST`, add `do_PUT`). Test: `ai2/tests/test_gwproxy.py`.

**Interfaces:**
- Produces: `gwproxy.match(method: str, path: str) -> bool`, `gwproxy.forward(method: str, path: str, headers: Mapping[str,str], body: bytes | None, base: str = "http://127.0.0.1:8766", timeout: int = 30) -> tuple[int, bytes, str]` (status, body, content-type). The AI2 route is `/api/gw/<path>`, which calls `forward(method, <path>, self.headers, body)` after `_auth` passes, and returns 502 `{"error":"Gateway unavailable"}` on a connection error or timeout.

- [ ] **Step 1: Write failing tests** in `tests/test_gwproxy.py`. A fake gateway is an `http.server` on port 0 that records method, path, headers and body, and replies from a per-path table.
  - `test_gw_rejects_off_list`: `match()` is False for `GET internal/stop`, `POST api/tasks/x/cancel`, `GET api/tasks/../internal/stop`, `GET api/tasks/%2e%2e` and `DELETE api/tasks/x`. Through AI2, `GET /api/gw/internal/stop` → 404 and the fake gateway receives nothing.
  - `test_gw_forwards_identity_and_guard`: `POST /api/gw/api/tasks/t1/approve` through AI2 → the fake gateway sees `Tailscale-User-Login`, the same `Cookie` and `X-Gateway-Request: 1`, and does **not** see `X-AI2-Request`.
  - `test_gw_passes_409_through`: the fake gateway returns 409 `{"accepted":false}`, and AI2 returns 409 with the same JSON.
  - `test_gw_upstream_down_returns_502`: `forward(..., base="http://127.0.0.1:1")` gives 502 through AI2.
  - `test_gw_requires_ai2_auth`: no Tailscale identity → 403, and nothing is forwarded.
- [ ] **Step 2:** Run `..\gateway\.venv\Scripts\python.exe -m unittest tests.test_gwproxy -v` and expect failures (module missing).
- [ ] **Step 3:** Implement `gwproxy.py`. Use regexes anchored to the full path and reject any path containing `%` or `..` before matching. Use `urllib.request` and read `HTTPError` bodies so 4xx/5xx pass through unchanged. In `ai2_server.py`, add the `/api/gw/` branch at the top of `do_GET` and `do_POST`, and a new `do_PUT` (AI2's write header is still required for POST/PUT). Make the gateway base URL configurable through `cfg.get("gateway_ui_url", "http://127.0.0.1:8766")` so tests can point it at the fake.
- [ ] **Step 4:** Run the new tests and the existing `tests.test_ai2`, and expect all to pass.
- [ ] **Step 5:** Commit: `feat: allowlisted gateway pass-through for approvals`.

### Task 2: Image storage and vision requests (server)

**Files:** Modify `ai2/ai2_server.py` (Store, Models, `do_GET`, message POST, `DEFAULTS`). Test: `ai2/tests/test_images.py`.

**Interfaces:**
- Produces:
  - `Store.add_attachment(cid: str, message_id: int, mime: str, data: bytes) -> dict` (keys `id`, `mime`, `bytes`, `sha256`), with files at `DATA_DIR/attachments/<cid>/<sha256>.<ext>`.
  - `Store.attachment(aid: str) -> tuple[dict, bytes] | None`.
  - `Store.conversation()` messages gain `attachments: [{"id","mime"}]`.
  - `Models.supports_images(model: str) -> bool`: DeepSeek is False; OpenRouter is True when the cached model's `architecture.input_modalities` contains `"image"`. Add `vision` to each entry `openrouter_list()` returns.
  - `Models.default_vision_model(cfg) -> str | None`: `cfg["vision_default_model"]` if it's set and vision-capable, else the first featured OpenRouter model with `vision=True`.
  - `build_user_content(text: str, images: list[tuple[str, bytes]]) -> str | list[dict]`.
  - The message POST accepts `"images": [{"mime": str, "base64": str}]`.
  - `GET /api/attachments/<id>` returns the bytes with the stored MIME and `Cache-Control: private, max-age=86400`.
- New `DEFAULTS` key: `"vision_default_model": ""`.

- [ ] **Step 1: Write failing tests**, reusing the `Ai2Test` harness pattern. FakeModels gains `supports_images` and returns True for models containing `vision`.
  - `test_image_message_stored_and_served`: POST to `openrouter:x/vision-1` with one 1×1 PNG → 202. `GET /api/attachments/<id>` → 200 with the same bytes and `image/png`. The last `models.last` user content is a list with a `{"type":"image_url"}` part whose URL starts with `data:image/png;base64,`.
  - `test_image_to_text_model_rejected`: the same to `deepseek:deepseek-chat` → 400 with `code == "model_cannot_see_images"` and a `suggested_model` key. The conversation has no new messages.
  - `test_rejects_non_image_bytes`: base64 of `b"hello"` with mime `image/jpeg` → 400.
  - `test_limits`: 5 images → 400, and one image with more than 3 MB decoded → 400.
  - `test_history_keeps_last_two_image_turns`: after 3 image turns, the request to the model has image parts only in the last 2 user turns, and the oldest has the text `[image: 1 attached earlier]`.
  - `test_attachment_requires_auth`: GET without identity → 403.
- [ ] **Step 2:** Run the tests and expect failures.
- [ ] **Step 3:** Implement. Add an `attachments(id TEXT PK, conversation_id, message_id INTEGER, mime, sha256, bytes INTEGER, created_at)` table in `Store.__init__` (`CREATE TABLE IF NOT EXISTS`). Magic bytes: `\xff\xd8\xff` → jpeg; `\x89PNG\r\n\x1a\n` → png; `RIFF....WEBP` → webp. For the 8 MB cap, `_body(limit)` takes a limit argument, and the message route passes `8*1024*1024`. Validate the images before `store.add_message`. Build history from stored attachments, reading files from disk.
- [ ] **Step 4:** Run all AI2 tests and expect them to pass.
- [ ] **Step 5:** Commit: `feat: image attachments for vision models`.

### Task 3: Image UI

**Files:** Modify `ai2/static/index.html`.

**Interfaces:** It consumes Task 2's message `images` field, `attachments` on messages, `GET /api/attachments/<id>`, the 400 `model_cannot_see_images` response with `suggested_model`, and the `vision` flag in `/api/models`.

- [ ] **Step 1:** Add a 📎 button next to 🎤 that opens a hidden `<input type="file" accept="image/*" multiple>`, plus a paste handler on the composer for clipboard images.
- [ ] **Step 2:** Write `async function shrink(file) -> {mime:'image/jpeg', base64}`. It uses `createImageBitmap`, a canvas scaled to a 1600 px long edge, then `toBlob('image/jpeg', 0.85)`, and keeps at most 4 images.
- [ ] **Step 3:** The composer shows a thumbnail strip with a × on each. Send includes `images`, and the strip clears on 202.
- [ ] **Step 4:** On `model_cannot_see_images`, show an inline bar: "This model can't see images. [Switch to <suggested>]". Tapping it calls the existing model-change route, then resends.
- [ ] **Step 5:** Messages render `attachments` as 96 px thumbnails, and tapping one opens it full-size in a new tab. Mark vision models with 👁 in the model picker.
- [ ] **Step 6:** Verify in desktop Chrome through `browse` at `https://gem12-2.tail252895.ts.net/ai2/`: attach a PNG and send it to a vision model, and expect a reply describing it. Send the same to DeepSeek and expect the switch bar.
- [ ] **Step 7:** Commit: `feat: attach, paste and preview images`.

### Task 4: Inline approvals panel

**Files:** Modify `ai2/static/index.html`.

**Interfaces:** It consumes the Task 1 routes: `GET /api/gw/api/workspace` (`dispatches[]` with `status`, `reporting_level`), `GET /api/gw/api/tasks` (`tasks[]` with `status`), `GET /api/gw/api/codex/approvals` (`approvals[]` with `id`, `decision_submitted`), and the POST decision routes from the Global Constraints.

- [ ] **Step 1:** Replace the `<a href="/ai/">Open task approvals</a>` link with a 🔔 header badge showing the count of pending items:
  - tasks with `status == "awaiting_approval"`
  - dispatches with `status == "awaiting_approval"`
  - native approvals with `!decision_submitted`
- [ ] **Step 2:** Tapping the badge opens a panel. Each card shows the kind (Task, Send to Codex, or Codex command), the agent, the command or prompt (first 3 lines, tap to expand), the working directory and the age. **Allow** and **Deny** buttons: a native command needs a second tap ("Tap again to run"), and tasks or dispatches go through on one tap. Allow and Deny map to: task → `approve` / `reject`; dispatch → `approve` (no Deny button, because the gateway has no dispatch reject); native → `decision {"decision":"accept"|"decline"}`.
- [ ] **Step 3:** Results: 2xx removes the card and shows "Done". 409 shows "Already decided". 503 shows "Delivery uncertain: check the Codex turn" and keeps the card. 502 shows a "Gateway unavailable" banner.
- [ ] **Step 4:** Poll every 10 s while `document.visibilityState === "visible"`, and stop when hidden. Opening `./?approvals=1` opens the panel.
- [ ] **Step 5:** Verify with a **shadow gateway**: start `gateway.service` with an isolated project root, database and ports (see `Test-ShadowGatewayReload.py`), with AI2 `gateway_ui_url` pointing at it in a temporary config. Queue a task, approve it from AI2 in `browse`, and expect it to leave the list. A second approve through `/api/gw` returns 409. Don't touch production.
- [ ] **Step 6:** Commit: `feat: inline gateway approvals`.

### Task 5: Notification parity with `/ai`

**Files:** Modify `ai2/static/index.html` and `ai2/static/sw.js`.

**Interfaces:** It consumes `reporting_level` from `GET /api/gw/api/workspace`, `PUT /api/gw/api/preferences/reporting-level {"level": n}`, and the same task, dispatch and approval data as Task 4.

- [ ] **Step 1:** Settings gets a **Reporting level** select (0 Off, 1 Critical, 2 Milestones, 3 Task status) bound to the gateway's shared level. A change PUTs it, and the value shown is whatever the gateway returns. Levels 4–5 (selected-task log progress) aren't ported; if the gateway reports 4 or 5, show it read-only as "4/5 (set in /ai)" and treat it as 3.
- [ ] **Step 2:** Status-change notices: keep a `seen` map `{id: status}` in `localStorage['ai2.seen']`. On each poll, when `qualifies(status)` (the Global Constraints rules) is true and `seen[id] !== status`, show a notice, then record it. **No notices on the first poll after load** (same as `/ai`'s `initialized` guard).
- [ ] **Step 3:** Delivery: use `swReg.showNotification("GEM12 · <status>", {body: label, tag: id, data:{url:"./?approvals=1"}})`. This is the service-worker API, which works in the iPhone Home Screen app, where `new Notification()` doesn't. Fall back to an in-page toast if permission isn't granted. The existing reply Web Push, the `sw.js` click handling and the read-aloud flow stay unchanged.
- [ ] **Step 4:** Add a **Speak progress** button: one sentence with the counts of awaiting, running and failed items plus the newest completed item, using the existing `say()`.
- [ ] **Step 5:** Verify in `browse`: set the level to 2 in AI2, open `/ai`, and expect the same level there. With the shadow gateway from Task 4, queue a task and expect one "GEM12 · awaiting_approval" notification and no duplicate on the next poll.
- [ ] **Step 6:** Commit: `feat: /ai reporting-level notifications in AI2`.

### Task 6: Deploy and phone acceptance

- [ ] **Step 1:** Run `scripts\Stop-Ai2.ps1`, then `scripts\Start-Ai2.ps1`, and check that `GET /api/status` through the dashboard returns 200 (Tailscale URL in `browse`).
- [ ] **Step 2:** The user checks on the iPhone Home Screen app:
  - (a) a camera photo is described by a vision model;
  - (b) a pending gateway item is approved from a card;
  - (c) a status notification arrives at level 2 while the app is open;
  - (d) the existing reply push still arrives with the phone locked.
- [ ] **Step 3:** Update `ai2/README.md` (images, approvals, reporting level, and that background approval push is pending), then commit with `docs: AI2 single phone hub`.

### Deferred (blocked on the gateway cutover; needs Codex or the user)

- **Background push for new approvals while the app is closed.** The gateway's MCP tools don't expose dispatches or native approvals, and AI2's background thread has no user identity to forward. This needs one read-only gateway endpoint or MCP tool, `get_pending_decisions`. Ask Codex after the cutover, then have AI2 poll it every 15 s and push through `webpush.py`.
- **Codex sessions panel** (spec §4): after the cutover, as a separate plan.

## Delegation

- Tasks 1–3 go to OpenCode with `deepseek/deepseek-v4-pro`, one task per run, with this plan and the spec as context. Claude reviews each diff and reruns the tests.
- Tasks 0, 4, 5 and 6 are Claude's. Codex reviews Task 4 after the cutover.
