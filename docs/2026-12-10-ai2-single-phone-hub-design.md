# AI2 as the single phone hub: design

**Date:** 2026-12-10. **Status:** proposed and awaiting user approval. **Owner:** Claude (lead). Implementation is delegated and Claude reviews it.

## Why

The user supervises the AI-VFX homelab mainly from an iPhone. Today there are two half-finished phone UIs. `/ai` (the gateway) handles Codex dispatch and approvals but is awkward to use. `/ai2` is a good chat with models, voice and push, but it can't take images, and its "Open task approvals" button just links to `/ai`. The user chose **option A**: `/ai2` becomes the one phone app, and `/ai` becomes the back end.

## Goals

1. **Images:** attach from the camera, the photo library or the clipboard, see thumbnails in the thread, and send them to vision-capable models.
2. **Inline approvals:** pending gateway tasks, Codex dispatches and native Codex command approvals appear as cards in `/ai2` with **Allow / Deny**, and the decision takes effect without leaving the page.
3. **Codex sessions:** see Codex threads registered with the gateway (status, recent transcript) and send a message to one. The gateway's dispatch approval rules still apply.

## Non-goals

- No changes to the gateway's approval logic, replay or exactly-once guarantees (Codex's tested work), and no edits to `gateway/` during its cutover.
- No new public exposure and no new listeners. AI2 stays on 127.0.0.1:8767 behind the dashboard proxy and Tailscale Serve.
- No farm actions (power, Deadline submission, shell) from AI2.
- `/ai` is not deleted. It remains as a fallback and admin view.

## Anti-goals (a failure even if it works)

- An approval that a model, a tool result or a background process could trigger. **Every decision must come from a human tap that carries the user's own signed-in request.**
- A second approval store that can drift from the gateway's.
- Images sent to a model that silently drops them. If the chosen model can't see images, say so before sending.

## Constraints

- AI2 already requires a Tailscale identity and the `hlc_session` cookie, plus `X-AI2-Request: 1` on writes.
- The gateway UI (127.0.0.1:8766) authorises using `Tailscale-User-Login` and the dashboard cookie, and requires `X-Gateway-Request: 1` on writes (`gateway/gateway/mobile_ui.py:65`).
- iPhone Safari PWA: `<input type="file" accept="image/*">` offers both camera and library. Photos can be over 5 MB, so they're downscaled on the phone.
- Keys stay in the user environment and are never sent to the browser.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | AI2 forwards the user's own auth headers to an **allowlist** of gateway endpoints (a thin pass-through) | Reuses the gateway's approval semantics exactly. The gateway still checks identity itself. A small amount of new code. |
| B | Give AI2 its own approval API (a direct DB write or MCP tool) | Duplicates logic, bypasses the gateway's identity check and risks drift. Rejected. |
| C | Embed `/ai` in an iframe | The gateway's CSP sets `frame-ancestors 'none'`, and the UX stays poor. Rejected. |

## Design

### 1. Gateway pass-through (`ai2_server.py`)
- The route is `/api/gw/<path>`, forwarding to `http://127.0.0.1:8766/<path>`.
- It only runs after AI2's own `_auth` passes. Only exactly these routes are allowed:
  - `GET  api/workspace`, `GET api/tasks`, `GET api/tasks/<id>`
  - `POST api/tasks/<id>/approve`, `POST api/tasks/<id>/reject`
  - `GET  api/codex/approvals`, `POST api/codex/approvals/<key>/decision` (body `{"decision":"accept"|"decline"}` only)
  - `POST api/dispatches/<id>/approve`
  - `GET  api/codex/threads`, `GET api/codex/threads/<id>`
  - `POST api/conversations/<id>/messages` and `POST api/conversations/<id>/dispatch` (for sending to Codex)
- It forwards only `Tailscale-User-Login`, `Cookie` and `Content-Type`, and adds `X-Gateway-Request: 1` on POST. Gateway status codes and bodies pass through unchanged (409 for a duplicate, 503 for an uncertain delivery).
- Path segments are validated (`[A-Za-z0-9_-]{1,128}`). The body is capped at 32 MB. The timeout is 30 s.
- **Approvals never go through the model or MCP path.** The model's tool allowlist stays unchanged.

### 2. Inline approvals UI (`static/index.html`)
- A badge in the header shows the number of pending items, polled every 10 s while the app is open.
- A pull-down panel shows cards for each pending task, dispatch and native Codex approval. Each card shows the agent, the exact command or prompt (expandable), the working directory and the time. **Allow** and **Deny** buttons need a second tap to confirm on commands.
- On a 409 the card shows "already decided". On a 503 it shows "delivery uncertain: check the Codex turn", and the card stays until the next poll.
- A push notification (existing `webpush.py`) fires for each newly pending approval and deep-links to the panel. "One tap" means open the notification, then tap Allow.
- The "Open task approvals" link is replaced by this panel.

### 3. Images
- A 📎 button and paste handler accept up to 4 images, each **downscaled on the phone to a 1600 px long edge as JPEG at quality 0.85** (with HEIC converted by the browser). The composer shows thumbnails with a remove ×.
- Storage: `ai2\data\attachments\<conversation>\<sha256>.jpg`, with a metadata row in a new `attachments` table. Served through an authenticated `GET /api/attachments/<id>`.
- The model call uses OpenAI-style content parts (`{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,…"}}`) for OpenRouter models whose `architecture.input_modalities` includes `image`. DeepSeek and text-only models: the send button warns, and a one-tap "Switch to <default vision model>" option is offered. The default vision model is configurable in `config.json` (`vision_default_model`).
- Older images in long threads are sent only for the last N=2 image-bearing user turns. Earlier images are replaced by `[image: filename]` to control cost.

### 4. Codex sessions panel
- It lists the registered Codex threads (from `api/codex/threads`) with model, status and last activity, and a tap opens a read-only transcript.
- "Send to Codex" posts the message (with images as attachments) to the gateway conversation, then creates a dispatch. The dispatch then appears in the approvals panel, so the gateway's approval rule still holds.

## Testing and acceptance

- **Unit tests** (`ai2/tests`): the allowlist rejects anything off the list and unsafe path segments; headers are forwarded and the guard header is added; images are stored, de-duplicated and served only with auth; content parts are built only for vision models.
- **Local integration:** start a **shadow gateway** with isolated data (`scripts/Test-ShadowGatewayReload.py` pattern), queue a task, and approve it through AI2's pass-through. Verify it runs once and a second approve returns 409.
- **On the phone (required before "done"):** on the iPhone over Tailscale, attach a camera photo and get a vision model's description of it; approve a pending gateway task from the card; receive a push for a new approval.
- The existing 8 AI2 tests still pass.

## Delegation

| Package | Implementer | Reviewer |
|---|---|---|
| 1 Pass-through + tests | OpenCode / DeepSeek (`deepseek-v4-pro`) | Claude |
| 3 Images (server + UI) | OpenCode / DeepSeek | Claude |
| 2 Approvals UI + push | Claude (security-sensitive UX) | Codex review after its cutover |
| 4 Codex sessions panel | after the cutover lands, by Codex or DeepSeek | Claude |

## Left to the builder

The visual details of the cards and thumbnails (match the existing AI2 dark style), the poll back-off when the app is in the background, and the exact table schema.

## Open risks

- The cutover may switch the gateway to `external_codex` mode, which requires the dashboard cookie on every request. The pass-through already forwards it, but this must be re-tested after the cutover.
- Back up AI2's `data\` (images and database) with the same SQLite backup to the NAS that the gateway uses. That's tracked separately in backlog item 4.
