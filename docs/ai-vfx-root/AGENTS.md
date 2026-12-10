# Model routing and Claude credit policy (C:\AI-VFX and homelab)

Applies to every agent working here: Claude Code, Codex, OpenCode, Antigravity (agy), DeepSeek/OpenRouter via AI2.
Set 2026-12-11 by Edward. The routing table itself lives in `ai2\routing.json`; this file is the why and the rules.

## Why
Claude is on a Pro plan (annual). Once Pro's weekly limit is used, Claude keeps working by silently billing
**paid usage credits** (capped at $50/month). The goal is to stay under the weekly limit so credits are never touched.
Weekly reset: **Friday 06:00 UTC** (7 PM NZDT, 6 PM NZST).

## Who does what
| Work | Send to | How |
|---|---|---|
| Quick answers, summaries, log/dump reading, drafts | DeepSeek Flash | `ai2\delegate.py deepseek` |
| Harder reasoning that still isn't critical | DeepSeek V4 Pro | `ai2\delegate.py deepseek --reasoner` |
| Research, docs/manuals/NAS synthesis, planning, ordinary scripting | Antigravity (Google account quota) | `ai2\delegate.py agy` |
| Writing and running code, refactors, boilerplate, tests | Codex | `ai2\delegate.py codex --dir C:\AI-VFX\work\<task>` |
| Shell-heavy or bounded coding tasks | OpenCode on DeepSeek Flash | `ai2\delegate.py opencode --dir ...` |
| Bulk/batch LLM jobs | OpenRouter DeepSeek as Deadline `ai-batch` jobs | `W:\Homelab\templates\ai-batch` |
| Architecture decisions, security-sensitive gateway/router/MongoDB/service-account changes, final review of risky diffs, hard debugging others failed on | **Claude** (Sonnet; Opus only for `deep`) | AI2 `ask_claude` |

## Rules
- Try the cheaper agent first. Escalate to Claude only for the last row above, and give it a tight, self-contained brief.
- When Claude runs, it plans, splits and reviews; the bulk of the work is delegated (it cannot edit files in AI2 mode).
- AI2 enforces a weekly Claude budget (`claude_weekly_runs_limit`, `claude_weekly_api_equiv_usd_limit` in `ai2\config.json`)
  counted from the Friday reset, plus the daily cap. When it says Claude is blocked or paused, use DeepSeek/agy and say so.
- If the Claude usage page shows the weekly limit hit ("now using usage credits"), pause headless Claude until the reset:
  `C:\AI-VFX\gateway\.venv\Scripts\python.exe C:\AI-VFX\ai2\claude_bridge.py pause` (`resume` / `status` also work).
- Never buy usage credits, raise the spend limit, or turn on auto-reload. That is Edward's call.
- Check costs with `ai2\delegate.py usage` (today) and `ai2\claude_bridge.py status` (this week).
