"""Delegation helper for the headless Claude orchestrator that AI2 starts.

Claude calls this through its Bash tool to hand work to cheaper agents:

    PY=C:/AI-VFX/gateway/.venv/Scripts/python.exe
    $PY C:/AI-VFX/ai2/delegate.py deepseek [--reasoner] <<'EOF'
    prompt...
    EOF
    $PY C:/AI-VFX/ai2/delegate.py openrouter --model google/gemini-2.5-pro <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py codex --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py opencode --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py usage            # today's delegations and spend

The prompt is read from stdin. Code agents (codex, opencode) may only work in a folder under
C:\\AI-VFX\\work. Every call is logged to data/delegations.jsonl (no prompts or keys, just
agent, size, tokens, cost and duration) so usage can be measured. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "data" / "delegations.jsonl"
CONFIG = ROOT / "config.json"
WORK_ROOT = Path(r"C:\AI-VFX\work")
MAX_OUT = 12000
DEFAULTS = {"delegate_openrouter_daily_usd_limit": 3.0, "delegate_code_timeout_s": 1800}


def cfg() -> dict:
    out = dict(DEFAULTS)
    try:
        out.update(json.loads(CONFIG.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return out


def get_key(name: str) -> str:
    value = os.environ.get(name, "")
    if not value and sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                value = str(winreg.QueryValueEx(k, name)[0])
        except OSError:
            value = ""
    if not value.strip():
        sys.exit(f"{name} is not set")
    return value.strip()


def log(record: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def today_records() -> list[dict]:
    day = datetime.now(timezone.utc).date().isoformat()
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("at", "")).startswith(day):
            out.append(r)
    return out


def clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_OUT else text[:2000] + "\n...[trimmed]...\n" + text[-(MAX_OUT - 2100):]


def read_prompt() -> str:
    prompt = sys.stdin.read().strip()
    if not prompt:
        sys.exit("no prompt on stdin")
    return prompt


def chat(url: str, key: str, body: dict, timeout: int = 300) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read(500).decode('utf-8', 'replace')}")


def run_deepseek(args) -> None:
    prompt, t0 = read_prompt(), time.time()
    model = "deepseek-reasoner" if args.reasoner else "deepseek-chat"
    msgs = ([{"role": "system", "content": args.system}] if args.system else []) + [{"role": "user", "content": prompt}]
    r = chat("https://api.deepseek.com/chat/completions", get_key("DEEPSEEK_API_KEY"),
             {"model": model, "messages": msgs, "max_tokens": args.max_tokens, "stream": False})
    u = r.get("usage") or {}
    log({"agent": "deepseek", "model": model, "prompt_chars": len(prompt), "in_tokens": u.get("prompt_tokens"),
         "cached_tokens": u.get("prompt_cache_hit_tokens"), "out_tokens": u.get("completion_tokens"), "secs": round(time.time() - t0, 1)})
    print(clip(r["choices"][0]["message"]["content"] or ""))


def run_openrouter(args) -> None:
    limit = float(cfg()["delegate_openrouter_daily_usd_limit"])
    spent = sum(float(r.get("cost_usd") or 0) for r in today_records() if r.get("agent") == "openrouter")
    if spent >= limit:
        sys.exit(f"OpenRouter delegation cap reached today (${spent:.2f} of ${limit:.2f}); use deepseek instead")
    prompt, t0 = read_prompt(), time.time()
    msgs = ([{"role": "system", "content": args.system}] if args.system else []) + [{"role": "user", "content": prompt}]
    r = chat("https://openrouter.ai/api/v1/chat/completions", get_key("OPENROUTER_API_KEY"),
             {"model": args.model, "messages": msgs, "max_tokens": args.max_tokens, "usage": {"include": True}})
    u = r.get("usage") or {}
    log({"agent": "openrouter", "model": args.model, "prompt_chars": len(prompt), "in_tokens": u.get("prompt_tokens"),
         "out_tokens": u.get("completion_tokens"), "cost_usd": u.get("cost"), "secs": round(time.time() - t0, 1)})
    print(clip(r["choices"][0]["message"]["content"] or ""))


def work_dir(raw: str) -> Path:
    d = Path(raw).resolve()
    root = WORK_ROOT.resolve()
    if d != root and root not in d.parents:
        sys.exit(f"--dir must be under {root}")
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_code_agent(args, agent: str) -> None:
    d, prompt, t0 = work_dir(args.dir), read_prompt(), time.time()
    rules = ("Work only inside the current directory. Do not touch network shares, credentials, farm controls, "
             "SSH or other directories. Do not run Houdini, renders or Deadline jobs. Never delete files outside "
             "this directory. Finish with a short list of files changed and anything left undone.\n\n")
    if agent == "codex":
        exe = shutil.which("codex") or sys.exit("codex not found")
        cmd = [exe, "exec", "--sandbox", "workspace-write", "--cd", str(d), "--skip-git-repo-check", "-"]
        stdin = rules + prompt
    else:
        exe = shutil.which("opencode") or sys.exit("opencode not found")
        cmd = [exe, "run", "-m", args.model or "deepseek/deepseek-chat", "--title", "ai2-delegate", rules + prompt]
        stdin = ""
    timeout = int(cfg()["delegate_code_timeout_s"])
    try:
        p = subprocess.run(cmd, cwd=str(d), input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rc, out = p.returncode, (p.stdout or "") + ("\n[stderr]\n" + p.stderr[-3000:] if p.stderr.strip() else "")
    except subprocess.TimeoutExpired as e:
        rc, out = -1, f"timed out after {timeout}s\n" + str(e.stdout or "")[-4000:]
    log({"agent": agent, "model": args.model or ("default" if agent == "codex" else "deepseek/deepseek-chat"),
         "dir": str(d), "prompt_chars": len(prompt), "rc": rc, "secs": round(time.time() - t0, 1)})
    print(f"[{agent} exit {rc} in {d}]")
    print(clip(out))


def run_usage(_args) -> None:
    recs = today_records()
    by: dict[str, dict] = {}
    for r in recs:
        b = by.setdefault(r.get("agent", "?"), {"calls": 0, "in_tokens": 0, "out_tokens": 0, "cost_usd": 0.0})
        b["calls"] += 1
        b["in_tokens"] += int(r.get("in_tokens") or 0)
        b["out_tokens"] += int(r.get("out_tokens") or 0)
        b["cost_usd"] += float(r.get("cost_usd") or 0)
    print(json.dumps(by, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("deepseek")
    d.add_argument("--reasoner", action="store_true")
    d.add_argument("--system", default="")
    d.add_argument("--max-tokens", type=int, default=4000)
    o = sub.add_parser("openrouter")
    o.add_argument("--model", required=True)
    o.add_argument("--system", default="")
    o.add_argument("--max-tokens", type=int, default=4000)
    for name in ("codex", "opencode"):
        c = sub.add_parser(name)
        c.add_argument("--dir", required=True)
        c.add_argument("--model", default="")
    sub.add_parser("usage")
    args = ap.parse_args()
    {"deepseek": run_deepseek, "openrouter": run_openrouter, "usage": run_usage,
     "codex": lambda a: run_code_agent(a, "codex"), "opencode": lambda a: run_code_agent(a, "opencode")}[args.cmd](args)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
