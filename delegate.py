"""Delegation helper for the headless Claude orchestrator that AI2 starts.

Claude calls this through its Bash tool to hand work to cheaper agents:

    PY=C:/AI-VFX/gateway/.venv/Scripts/python.exe
    $PY C:/AI-VFX/ai2/delegate.py deepseek [--reasoner] <<'EOF'
    prompt...
    EOF
    $PY C:/AI-VFX/ai2/delegate.py openrouter [--model google/gemini-2.5-pro] <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py codex --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py opencode --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
    $PY C:/AI-VFX/ai2/delegate.py agy --dir C:/AI-VFX/work/<task> <<'EOF' ... EOF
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import routing  # noqa: E402

LOG = ROOT / "data" / "delegations.jsonl"
CONFIG = ROOT / "config.json"
WORK_ROOT = Path(r"C:\AI-VFX\work")
MAX_OUT = 12000
DEFAULTS = {"delegate_openrouter_daily_usd_limit": 3.0, "delegate_code_timeout_s": 1800}
DEEPSEEK_PRICING = {
    # Off-peak USD per 1M tokens (Peak M-F 01:00-04:00 & 06:00-10:00 UTC is 2x).
    "deepseek-flash": (0.003, 0.15, 0.60),
    "deepseek-chat": (0.003, 0.15, 0.60),
    "deepseek-v4-pro": (0.022, 0.66, 1.98),
    "deepseek-reasoner": (0.022, 0.66, 1.98),
}


def _deepseek_cost(model: str, usage: dict, now_utc: datetime | None = None) -> float | None:
    rates = DEEPSEEK_PRICING.get(model)
    if not rates:
        return None
    dt = now_utc or datetime.now(timezone.utc)
    peak = dt.weekday() < 5 and (1 <= dt.hour < 4 or 6 <= dt.hour < 10)
    mult = 2.0 if peak else 1.0
    in_tok = int(usage.get("prompt_tokens") or 0)
    hit = min(in_tok, int(usage.get("prompt_cache_hit_tokens") or 0))
    miss = max(0, in_tok - hit)
    out_tok = int(usage.get("completion_tokens") or 0)
    hit_r, miss_r, out_r = rates
    return round(((hit * hit_r + miss * miss_r + out_tok * out_r) * mult) / 1_000_000, 6)


def _find_opencode() -> str | None:
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        cli_root = Path(appdata) / "ai.opencode.desktop" / "cli"
        if cli_root.is_dir():
            candidates = sorted(cli_root.glob("*-x64/opencode-cli.exe"), reverse=True)
            if candidates:
                return str(candidates[0])
    return shutil.which("opencode")


def _find_agy() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cand = Path(local) / "agy" / "bin" / "agy.exe"
        if cand.is_file():
            return str(cand)
    return None


def cfg() -> dict:
    out = dict(DEFAULTS)
    raw: dict = {}
    try:
        loaded = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            raw = loaded
            out.update(loaded)
    except (OSError, ValueError):
        pass
    return routing.apply_routing(out, raw)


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
    default_ds = routing.role_target("quick").removeprefix("deepseek:") or "deepseek-flash"
    model = "deepseek-v4-pro" if args.reasoner else default_ds
    model = {"deepseek-chat": "deepseek-flash", "deepseek-reasoner": "deepseek-v4-pro"}.get(model, model)
    msgs = ([{"role": "system", "content": args.system}] if args.system else []) + [{"role": "user", "content": prompt}]
    r = chat("https://api.deepseek.com/chat/completions", get_key("DEEPSEEK_API_KEY"),
             {"model": model, "messages": msgs, "max_tokens": max(int(args.max_tokens), 8000), "stream": False})
    u = r.get("usage") or {}
    cost = _deepseek_cost(model, u)
    log({"agent": "deepseek", "model": model, "prompt_chars": len(prompt), "in_tokens": u.get("prompt_tokens"),
         "cached_tokens": u.get("prompt_cache_hit_tokens"), "out_tokens": u.get("completion_tokens"),
         "cost_usd": cost, "secs": round(time.time() - t0, 1)})
    print(clip(r["choices"][0]["message"]["content"] or ""))


def run_openrouter(args) -> None:
    limit = float(cfg()["delegate_openrouter_daily_usd_limit"])
    spent = sum(float(r.get("cost_usd") or 0) for r in today_records() if r.get("agent") == "openrouter")
    if spent >= limit:
        sys.exit(f"OpenRouter delegation cap reached today (${spent:.2f} of ${limit:.2f}); use deepseek instead")
    prompt, t0 = read_prompt(), time.time()
    model = args.model or routing.role_target("bulk").removeprefix("openrouter:") or "~deepseek/deepseek-flash-latest"
    msgs = ([{"role": "system", "content": args.system}] if args.system else []) + [{"role": "user", "content": prompt}]
    r = chat("https://openrouter.ai/api/v1/chat/completions", get_key("OPENROUTER_API_KEY"),
             {"model": model, "messages": msgs, "max_tokens": args.max_tokens, "usage": {"include": True}})
    u = r.get("usage") or {}
    log({"agent": "openrouter", "model": model, "prompt_chars": len(prompt), "in_tokens": u.get("prompt_tokens"),
         "out_tokens": u.get("completion_tokens"), "cost_usd": u.get("cost"), "secs": round(time.time() - t0, 1)})
    print(clip(r["choices"][0]["message"]["content"] or ""))


def work_dir(raw: str) -> Path:
    d = Path(raw).resolve()
    root = WORK_ROOT.resolve()
    if d != root and root not in d.parents:
        sys.exit(f"--dir must be under {root}")
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_code_command(agent: str, exe: str, d: Path, rules_prompt: str, model: str = "", timeout: int = 1800) -> tuple[list[str], str | None, str]:
    if agent == "codex":
        return ([exe, "exec", "--sandbox", "workspace-write", "--cd", str(d), "--skip-git-repo-check", "-"],
                rules_prompt, model or "default")
    if agent == "opencode":
        chosen = model or routing.role_target("shell").removeprefix("opencode:") or "deepseek/deepseek-flash"
        chosen = {"deepseek/deepseek-chat": "deepseek/deepseek-flash", "deepseek/deepseek-reasoner": "deepseek/deepseek-v4-pro"}.get(chosen, chosen)
        return ([exe, "run", "--standalone", "-m", chosen, "--title", "ai2-delegate", rules_prompt], "", chosen)
    if agent == "agy":
        chosen = model or routing.role_target("agy_model") or "gemini-4-hydrogen-high"
        cmd = [exe, "--sandbox", "--mode", "plan", "--disable-slash-commands", "--print-timeout", f"{timeout}s", "--output-format", "text"]
        if chosen:
            cmd += ["--model", chosen]
        cmd += ["-p", rules_prompt]
        return (cmd, None, chosen)
    raise ValueError(f"unknown agent: {agent}")


def run_code_agent(args, agent: str) -> None:
    d, prompt, t0 = work_dir(args.dir), read_prompt(), time.time()
    rules = ("Work only inside the current directory. Do not touch network shares, credentials, farm controls, "
             "SSH or other directories. Do not run Houdini, renders or Deadline jobs. Never delete files outside "
             "this directory. Finish with a short list of files changed and anything left undone.\n\n")
    finders = {"codex": lambda: shutil.which("codex"), "opencode": _find_opencode, "agy": _find_agy}
    exe = finders[agent]() or sys.exit(f"{agent} not found")
    timeout = int(cfg()["delegate_code_timeout_s"])
    cmd, stdin_data, used_model = build_code_command(agent, exe, d, rules + prompt, args.model, timeout)
    run_kw: dict = {"cwd": str(d), "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
                    "timeout": timeout, "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if stdin_data is None:
        run_kw["stdin"] = subprocess.DEVNULL
    else:
        run_kw["input"] = stdin_data
    try:
        p = subprocess.run(cmd, **run_kw)
        rc, out = p.returncode, (p.stdout or "") + ("\n[stderr]\n" + p.stderr[-3000:] if p.stderr.strip() else "")
    except subprocess.TimeoutExpired as e:
        rc, out = -1, f"timed out after {timeout}s\n" + str(e.stdout or "")[-4000:]
    log({"agent": agent, "model": used_model, "dir": str(d), "prompt_chars": len(prompt), "rc": rc,
         "secs": round(time.time() - t0, 1)})
    print(f"[{agent} exit {rc} in {d}]")
    print(clip(out))


def run_route(args) -> None:
    table = dict(routing.DEFAULTS)
    table.update(routing.load_routing())
    if getattr(args, "role", ""):
        print(routing.role_target(args.role))
    else:
        print(json.dumps(table, indent=2))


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
    o.add_argument("--model", default="")
    o.add_argument("--system", default="")
    o.add_argument("--max-tokens", type=int, default=4000)
    for name in ("codex", "opencode", "agy"):
        c = sub.add_parser(name)
        c.add_argument("--dir", required=True)
        c.add_argument("--model", default="")
    rt = sub.add_parser("route")
    rt.add_argument("role", nargs="?", default="")
    sub.add_parser("usage")
    args = ap.parse_args()
    {"deepseek": run_deepseek, "openrouter": run_openrouter, "usage": run_usage, "route": run_route,
     "codex": lambda a: run_code_agent(a, "codex"), "opencode": lambda a: run_code_agent(a, "opencode"),
     "agy": lambda a: run_code_agent(a, "agy")}[args.cmd](args)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
