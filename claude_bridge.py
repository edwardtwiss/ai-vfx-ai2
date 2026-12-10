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
WORK_ROOT = Path(r"C:\AI-VFX\work")
CLAUDE_DIR = WORK_ROOT / "claude"
PYTHON = r"C:/AI-VFX/gateway/.venv/Scripts/python.exe"
DELEGATE = "C:/AI-VFX/ai2/delegate.py"
_lock = threading.Lock()

DEFAULTS = {
    "claude_escalation_enabled": True,
    "claude_model": "sonnet",          # everyday escalations
    "claude_deep_model": "opus",       # effort="deep" only
    "claude_daily_runs_limit": 10,
    "claude_timeout_s": 1800,
    "claude_max_turns": 40,
}

TOOL = {
    "type": "function",
    "function": {
        "name": "ask_claude",
        "description": (
            "Hand the request to Claude, the lead engineer, who can read files, search the web, and delegate "
            "coding or bulk work to Codex, OpenCode and DeepSeek. Use it for: changes to code, scripts or "
            "files; multi-step engineering; homelab or render-farm decisions; debugging; anything you would "
            "have to guess at. Do NOT use it for chit-chat, quick facts, explanations, rewording or anything "
            "you can answer well yourself: Claude has a limited weekly allowance."),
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
    "\nYou are the front desk. Answer simple things yourself. When a request needs real engineering, file or "
    "code changes, farm decisions, or careful judgment, call ask_claude once with a complete brief, and do "
    "not try to do that work yourself. Claude's reply is shown to the user directly.")

ORCHESTRATOR_PROMPT = f"""You were called from AI2, the user's phone hub, by the DeepSeek front-desk model.
You are the lead engineer and router. Conserve your own usage: the user's weekly Claude allowance is limited.
Plan, decide, review, and delegate the bulk of the work:
- Drafting, summarising, bulk text, second opinions, simple code: DeepSeek (cheap):
  {PYTHON} {DELEGATE} deepseek [--reasoner] <<'EOF'
  ...prompt...
  EOF
- Long context or a different model family: {PYTHON} {DELEGATE} openrouter --model <id> <<'EOF' ... EOF
  (daily cap applies; for example google/gemini-2.5-pro or qwen/qwen3-coder)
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
