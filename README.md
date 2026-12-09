# AI2 (prototype)

A chat-first AI Hub for GEM12, next to the existing `/ai/` hub (which is unchanged). Started 2026-12-10.

- **Phone URL** (once the dashboard route is added): `https://gem12-2.tail252895.ts.net/ai2/`. Tailscale must be on and you must be signed in to Homelab Control. On iPhone, open it in Safari, then Share → Add to Home Screen.
- **Models:** DeepSeek direct (default `deepseek-chat`, plus `deepseek-reasoner`) and every OpenRouter model. The picker loads OpenRouter's live list with prices, and features the newest 3 models of each major family. Each conversation remembers its model.
- **Voice:** 🎤 uses the browser's speech recognition. If the browser blocks it (common in iPhone home-screen apps), use the keyboard microphone. "Send when I stop talking" sends automatically. Read aloud: Off, Important (the model adds a `SPEAK:` line only for decisions, warnings, failures and finished results) or All. Each reply has a Read button.
- **Background replies and notifications:** sending returns at once, and GEM12 works out the reply even if the phone is locked. Web Push (⚙ → Turn on notifications; on iPhone this works only in the Home Screen app) sends the `SPEAK:` line or the start of the reply. Tapping it opens that reply and reads it aloud, or shows a big ▶ button if iPhone blocks speech without a tap. You can choose every reply or important replies only. Push is implemented in `webpush.py` (RFC 8291/8292, using only `cryptography`). The VAPID private key is `data\vapid_private.pem`; keep it local. The VAPID contact is `push_subject` in config, generic by default. If Apple rejects it (the test shows HTTP 403), set it to a real `mailto:`.
- **Cost:** OpenRouter spending is capped per day (`openrouter_daily_usd_limit` in `config.json`, default $2). Also set a credit limit on the OpenRouter key itself. DeepSeek is prepaid, so its balance is the cap.
- **Gateway tools:** each conversation has an **Allow gateway tools** checkbox, off by default. When enabled, DeepSeek/OpenRouter can call the local MCP gateway for read-only system/farm/agent/audit status and task status/results. `submit_task` only creates a pending development task; approve it separately in the gateway before it runs. AI2 does not expose power, cancel, shell, SSH, Deadline submission, or Houdini tools.
- **Images (2026-12-10):** 📎 attaches up to 4 photos (camera, library or paste). They're shrunk on the phone to 1600 px JPEG and stored in `data\attachments`. Only vision models (image in, text out; 👁 in the picker) get them. A text-only model shows a one-tap switch to the cheapest featured vision model, or set `vision_default_model` in `config.json`.
- **Approvals (🔔):** pending gateway tasks, Send-to-Codex dispatches and native Codex command approvals appear as cards with Allow/Deny. AI2 forwards your own Tailscale identity and dashboard cookie to an allowlist of gateway routes (`gwproxy.py`), so the gateway still decides who may approve and keeps exactly-once behaviour. Codex commands need a second tap.
- **Reporting level (⚙):** the same shared 0–3 level as `/ai`, with the same status rules. While AI2 is open, matching changes appear as notifications (through the service worker, which works in the iPhone Home Screen app). **Background push for new approvals while AI2 is closed is not built yet:** it needs a read-only pending-decisions endpoint in the gateway after the Codex cutover. Reply push works as before.
- **Design and plan:** `docs/2026-12-10-ai2-single-phone-hub-design.md` and `docs/plans/2026-12-10-ai2-single-phone-hub.md`. History is in local git (`git log`).
- **Local connection:** AI2 calls the existing MCP listener at `127.0.0.1:8765`. The start script uses `gateway\.venv\Scripts\python.exe`, where the MCP client is already installed. The UI shows whether the gateway is reachable.

## Run

```powershell
scripts\Set-AIKeys.ps1   # prompts for DEEPSEEK_API_KEY / OPENROUTER_API_KEY (hidden input, saved to user env)
scripts\Start-Ai2.ps1    # background process on 127.0.0.1:8767 (gateway Python/MCP SDK)
scripts\Stop-Ai2.ps1
..\gateway\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The keys are read on each request, so you don't need to restart after setting them. AI2 doesn't start at logon yet (there's no scheduled task).

After updating AI2 code, run `scripts\Stop-Ai2.ps1` and then `scripts\Start-Ai2.ps1` from the same interactive Windows user that runs AI2. The stop script checks that the recorded PID is this AI2 server before stopping it; if it cannot verify that, it leaves the process alone. Startup reports an older or unrelated listener on port 8767 instead of treating it as the updated service.

## Security

- It binds to loopback only. Every request needs a Tailscale Serve identity header and a valid Homelab Control session cookie (checked against `C:\Farm\control\data\session.key`). Writes also need `X-AI2-Request: 1`.
- Keys are never logged, stored in the DB, or returned. Prompts go only to DeepSeek or OpenRouter.
- Data: `data\ai2.sqlite3` (local, not backed up yet).

## Dashboard route

The dashboard proxy (`ai_proxy` in `W:\Homelab\control\app.py`, deployed to `C:\Farm\control\app\app.py`) also handles `/ai2` → `127.0.0.1:8767`.
