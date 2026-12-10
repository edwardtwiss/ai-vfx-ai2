"""Escalation from the AI2 front-desk model (DeepSeek by default) to Claude Code, run headless.

The front-desk model gets one extra tool, ask_claude. When it calls it, AI2 runs
`claude -p` in C:\\AI-VFX\\work\\claude with a small toolset: read/search files, the web, and
delegate.py (DeepSeek, OpenRouter, Codex, OpenCode). Claude cannot edit files itself, so
file changes go to the cheaper agents in a work folder. Claude's answer goes straight to
the user. Runs are capped per day, one at a time, and logged to data/claude_runs.jsonl
(usage only, not prompts) for measuring against the weekly allowance.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN_LOG = ROOT / "data" / "claude_runs.jsonl"
AGY_RUN_LOG = ROOT / "data" / "agy_runs.jsonl"
WORK_ROOT = Path(r"C:\AI-VFX\work")
CLAUDE_DIR = WORK_ROOT / "claude"
AGY_DIR = WORK_ROOT / "agy"
PYTHON = r"C:/AI-VFX/gateway/.venv/Scripts/python.exe"
DELEGATE = "C:/AI-VFX/ai2/delegate.py"
_lock = threading.Lock()
_agy_lock = threading.Lock()

DEFAULTS = {
    "claude_escalation_enabled": True,
    "claude_model": "sonnet",          # everyday escalations
    "claude_deep_model": "opus",       # effort="deep" only
    "claude_daily_runs_limit": 10,
    "claude_timeout_s": 1800,
    "claude_max_turns": 40,
    "agy_escalation_enabled": True,
    "agy_model": "gemini-4-hydrogen-high",
    "agy_timeout_s": 900,
}

AGY_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_agy",
        "description": (
            "Hand the request to Antigravity (Gemini 4 Hydrogen High on the user's Google account, zero extra Claude "
            "cost), which can read local and NAS (\\\\192.168.0.106\\Claude) files, inspect logs/manuals, search the "
            "web, run read-only farm checks, draft plans/scripts, and delegate coding to Codex or OpenCode. "
            "Prefer ask_agy BEFORE ask_claude for research, log/doc synthesis, farm/inventory checks, planning, "
            "and ordinary scripting."),
        "parameters": {
            "type": "object",
            "properties": {
                "brief": {"type": "string", "description": "A self-contained brief: what the user wants, why, "
                          "relevant details from the conversation, and what a good result looks like."},
                "mode": {"type": "string", "enum": ["plan", "accept-edits", "usage"],
                         "description": "plan (read-only analysis/research, default), accept-edits (only for writing under C:\\AI-VFX\\work\\agy), "
                                        "or usage (just report the Antigravity account's quota usage; use this for any quota/allowance question)"},
            },
            "required": ["brief"],
        },
    },
}

TOOL = {
    "type": "function",
    "function": {
        "name": "ask_claude",
        "description": (
            "Hand the request to Claude, the lead architect, ONLY for high-stakes architecture decisions, "
            "security-sensitive Gateway/router/MongoDB/service-account changes, final review of risky diffs, or "
            "hard debugging that ask_agy could not solve. Claude has a strict weekly allowance — prefer ask_agy first."),
        "parameters": {
            "type": "object",
            "properties": {
                "brief": {"type": "string", "description": "A self-contained brief: what the user wants, why, "
                          "relevant details from the conversation, and what a good result looks like."},
                "effort": {"type": "string", "enum": ["normal", "deep"],
                           "description": "deep only for hard design or debugging problems"},
            },
            "required": ["brief"],
        },
    },
}

ROUTER_PROMPT = (
    "\nYou are the front desk. Answer simple things yourself. For reading large logs/docs/manuals, web/driver "
    "research, farm/inventory reconciliation, planning, or ordinary PowerShell/Python work, call ask_agy first "
    "(included on the user's Google account). Call ask_claude ONLY for architecture decisions, security-sensitive "
    "Gateway/router/MongoDB changes, or final review of risky diffs. The escalated reply is shown to the user directly.")

ORCHESTRATOR_PROMPT = f"""You were called from AI2, the user's phone hub, by the DeepSeek front-desk model.
You are the lead engineer and router. Conserve your own usage: the user's weekly Claude allowance is limited.
Check routing policy with `{PYTHON} {DELEGATE} route`, then delegate the bulk of the work:
- Log/dump reading, summaries, drafts: DeepSeek (`deepseek-flash` default, `--reasoner` for `deepseek-v4-pro`):
  {PYTHON} {DELEGATE} deepseek [--reasoner] <<'EOF'
  ...prompt...
  EOF
- Doc/manual/NAS synthesis, web research, planning/splitting (free Google-account quota): Antigravity (`agy`):
  {PYTHON} {DELEGATE} agy [--mode plan|accept-edits] <<'EOF' ... EOF
- Long context or a different model family via OpenRouter: {PYTHON} {DELEGATE} openrouter --model <id> <<'EOF' ... EOF
- Code that must be written and run: Codex or OpenCode in a folder under C:/AI-VFX/work/<short-task-name>:
  {PYTHON} {DELEGATE} codex --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
  {PYTHON} {DELEGATE} opencode --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
  Then read the result files yourself and check them.
- Usage so far today: {PYTHON} {DELEGATE} usage
You cannot edit files directly. You can read and search anywhere and use the web. Follow the farm rules in
your CLAUDE.md: no local renders, no farm power or Deadline changes, no secrets, nothing outside the work
folder without the user's go-ahead. If something needs the user's decision or a full Claude Code session,
say so plainly instead of improvising.
Reply for a phone: at most about 150 words, plain sentences, what was done and where the results are. If the
user must hear something now, end with one line: SPEAK: <one short sentence>"""


def config(cfg: dict) -> dict:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in cfg.items() if k in DEFAULTS})
    return out


def _today_runs() -> int:
    day = datetime.now(timezone.utc).date().isoformat()
    try:
        return sum(1 for line in RUN_LOG.read_text(encoding="utf-8").splitlines() if f'"at": "{day}' in line)
    except OSError:
        return 0


def _log(record: dict) -> None:
    RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    with RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}) + "\n")


def build_command(exe: str, model: str, max_turns: int) -> list[str]:
    return [exe, "-p", "--model", model, "--output-format", "json", "--max-turns", str(max_turns),
            "--strict-mcp-config", "--append-system-prompt", ORCHESTRATOR_PROMPT,
            "--disallowedTools", "Edit", "Write", "NotebookEdit",
            "--allowedTools", "Read", "Glob", "Grep", "WebSearch", "WebFetch", f"Bash({PYTHON} {DELEGATE}:*)"]


def ask_claude(brief: str, user_text: str, cfg: dict, effort: str = "normal", runner=subprocess.run) -> dict:
    """Run Claude headless. Returns {"ok": bool, "text": str, "model": str}. Never raises."""
    c = config(cfg)
    if not c["claude_escalation_enabled"]:
        return {"ok": False, "text": "Claude escalation is turned off in AI2's config.", "model": ""}
    limit = int(c["claude_daily_runs_limit"])
    if _today_runs() >= limit:
        return {"ok": False, "model": "", "text": f"Claude has already been used {limit} times today (the AI2 cap). "
                "Answer as best you can and tell the user it can go to Claude tomorrow or from a Claude Code session."}
    exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude.exe")
    model = str(c["claude_deep_model"] if effort == "deep" else c["claude_model"])
    prompt = (f"Brief from the front-desk model:\n{brief.strip()}\n\n"
              f"The user's latest message, verbatim:\n{user_text.strip()}")
    CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    if not _lock.acquire(timeout=5):
        return {"ok": False, "model": "", "text": "Claude is busy with another AI2 request. Ask again in a few minutes."}
    t0 = time.time()
    try:
        try:
            p = runner(build_command(exe, model, int(c["claude_max_turns"])), cwd=str(CLAUDE_DIR), input=prompt,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=int(c["claude_timeout_s"]), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            _log({"model": model, "effort": effort, "ok": False, "error": "timeout", "secs": round(time.time() - t0)})
            return {"ok": False, "model": model, "text": "Claude ran out of time on this request."}
        try:
            out = json.loads(p.stdout)
        except ValueError:
            out = {"is_error": True, "result": (p.stdout or p.stderr or "").strip()[-1500:]}
        text = str(out.get("result") or "").strip()
        ok = p.returncode == 0 and not out.get("is_error") and bool(text)
        u = out.get("usage") or {}
        _log({"model": model, "effort": effort, "ok": ok, "turns": out.get("num_turns"),
              "in_tokens": u.get("input_tokens"), "cache_read": u.get("cache_read_input_tokens"),
              "cache_write": u.get("cache_creation_input_tokens"), "out_tokens": u.get("output_tokens"),
              "api_equiv_usd": out.get("total_cost_usd"), "secs": round(time.time() - t0),
              "session": out.get("session_id")})
        if not ok:
            return {"ok": False, "model": model, "text": f"Claude could not finish: {text[:600] or 'no output'}"}
        return {"ok": True, "model": model, "text": text}
    finally:
        _lock.release()


def _log_agy(record: dict) -> None:
    AGY_RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
    with AGY_RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}) + "\n")


def build_agy_command(exe: str, model: str, mode: str, prompt: str) -> list[str]:
    safe_mode = mode if mode in ("plan", "accept-edits") else "plan"
    return [exe, "--sandbox", "--mode", safe_mode, "--disable-slash-commands", "--output-format", "text",
            "--model", model, "-p", prompt]


def _agy_usage(exe: str, runner) -> dict:
    """Quota questions: run `agy usage` (read-only, no model call) instead of asking the agent to find it."""
    AGY_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        p = runner([exe, "usage"], cwd=str(AGY_DIR), input="", capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        _log_agy({"mode": "usage", "ok": False, "error": "timeout", "secs": round(time.time() - t0)})
        return {"ok": False, "model": "", "text": "Antigravity's usage check timed out."}
    text = (p.stdout or "").strip()
    ok = p.returncode == 0 and bool(text)
    _log_agy({"mode": "usage", "ok": ok, "rc": p.returncode, "out_chars": len(text), "secs": round(time.time() - t0)})
    if not ok:
        err = (p.stderr or text or "no output").strip()[-600:]
        return {"ok": False, "model": "", "text": f"Antigravity's usage check failed: {err}"}
    return {"ok": True, "model": "agy usage", "text": "Antigravity account usage (from `agy usage`):\n" + text}


def ask_agy(brief: str, user_text: str, cfg: dict, mode: str = "plan", runner=subprocess.run) -> dict:
    """Run Antigravity (agy) headless for phone escalations. Returns {"ok": bool, "text": str, "model": str}."""
    c = config(cfg)
    if not c["agy_escalation_enabled"]:
        return {"ok": False, "text": "Antigravity escalation is turned off in AI2's config.", "model": ""}
    exe = shutil.which("agy")
    if not exe:
        return {"ok": False, "text": "Antigravity CLI (agy) is not installed on PATH.", "model": ""}
    model = str(c["agy_model"])
    if mode == "usage":
        return _agy_usage(exe, runner)
    safe_mode = mode if mode in ("plan", "accept-edits") else "plan"
    prompt = (
        "You were called from AI2, the user's phone hub, by the DeepSeek front-desk model.\n"
        "Follow GEMINI.md and farm rules: no local renders, no farm shutdowns without approval, no secrets, "
        "do not modify files outside C:\\AI-VFX\\work\\agy without explicit approval.\n"
        "Reply for a phone: at most about 150 words, plain sentences, what was checked/done and any next step. "
        "If the user must hear something right away, end with one line: SPEAK: <one short sentence>\n\n"
        f"Brief from the front-desk model:\n{brief.strip()}\n\n"
        f"The user's latest message, verbatim:\n{user_text.strip()}"
    )
    AGY_DIR.mkdir(parents=True, exist_ok=True)
    if not _agy_lock.acquire(timeout=5):
        return {"ok": False, "model": "", "text": "Antigravity is busy with another AI2 request. Ask again shortly."}
    t0 = time.time()
    try:
        try:
            p = runner(build_agy_command(exe, model, safe_mode, prompt), cwd=str(AGY_DIR), input="",
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=int(c["agy_timeout_s"]), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            _log_agy({"model": model, "mode": safe_mode, "ok": False, "error": "timeout", "secs": round(time.time() - t0)})
            return {"ok": False, "model": model, "text": "Antigravity ran out of time on this request."}
        text = (p.stdout or "").strip()
        ok = p.returncode == 0 and bool(text)
        _log_agy({"model": model, "mode": safe_mode, "ok": ok, "rc": p.returncode,
                  "out_chars": len(text), "secs": round(time.time() - t0)})
        if not ok:
            err = (p.stderr or text or "no output").strip()[-600:]
            return {"ok": False, "model": model, "text": f"Antigravity could not finish: {err}"}
        return {"ok": True, "model": model, "text": text}
    finally:
        _agy_lock.release()
