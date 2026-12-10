"""Agent jobs for AI2: approved-once, headless runs of Codex, Claude Code, OpenCode or Antigravity.

Safety model (see docs/2026-12-10-ai2-agent-jobs-design.md):
- Command lines are fixed here and never built from model text; no permission-bypass flags.
- A job only runs after a human moves it proposed -> approved through AI2's authenticated API.
- Each job runs with cwd = an allowed folder (realpath inside job_roots, outside job_deny).
- API keys and tokens are stripped from the child environment (OpenCode gets the two it needs).
"""
from __future__ import annotations

import collections
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

DEFAULT_ROOTS = [r"C:\AI-VFX"]
DEFAULT_DENY = [r"C:\AI-VFX\gateway", r"C:\AI-VFX\ai2\data"]
LOG_CAP = 2 * 1024 * 1024
MAX_GOAL = 8000
PREAMBLE = ("You are working unattended for the GEM12 AI-VFX hub. Work only inside {folder}. "
            "Do not touch the render farm, Deadline, power, network settings, SSH or credentials. "
            "Do not commit or push. When done, end with a short summary of what you changed and how you verified it.\n\n")

AGENTS: dict[str, dict[str, str]] = {
    "codex": {"label": "Codex", "exe": "codex"},
    "claude": {"label": "Claude Code", "exe": "claude"},
    "opencode": {"label": "OpenCode", "exe": "opencode"},
    "agy": {"label": "Antigravity", "exe": "agy"},
}
_STATUSES = {"proposed", "approved", "running", "done", "failed", "cancelled", "rejected"}


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def resolve_exe(agent: str) -> str | None:
    name = AGENTS[agent]["exe"]
    found = shutil.which(name)
    if not found and agent == "agy":
        cand = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
        found = str(cand) if cand.is_file() else None
    return found


def _norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def _inside(child: str, parent: str) -> bool:
    child, parent = _norm(child), _norm(parent)
    return child == parent or child.startswith(parent.rstrip("\\/") + os.sep)


def check_folder(folder: str, cfg: dict) -> str:
    """Return the realpath of an allowed job folder, or raise ValueError."""
    if not folder or not str(folder).strip():
        raise ValueError("a folder is required")
    real = os.path.realpath(str(folder).strip())
    roots = cfg.get("job_roots") or DEFAULT_ROOTS
    deny = cfg.get("job_deny", DEFAULT_DENY)
    if not any(_inside(real, r) for r in roots):
        raise ValueError("folder is outside the allowed job roots")
    if any(_inside(real, d) for d in deny):
        raise ValueError("folder is on the job deny list")
    if not os.path.isdir(real):
        raise ValueError("folder does not exist")
    return real


def build_command(agent: str, folder: str, cfg: dict, prompt: str | None = None) -> list[str]:
    """Fixed, bypass-free command line. The prompt goes on stdin, except for agy (argv)."""
    if agent not in AGENTS:
        raise ValueError("unknown agent")
    exe = resolve_exe(agent) or AGENTS[agent]["exe"]
    if agent == "codex":
        return [exe, "exec", "-s", "workspace-write", "-C", folder, "--json", "--skip-git-repo-check", "-"]
    if agent == "claude":
        return [exe, "-p", "--permission-mode", "acceptEdits", "--output-format", "stream-json", "--verbose"]
    if agent == "opencode":
        return [exe, "run", "--model", str(cfg.get("job_opencode_model") or "deepseek/deepseek-v4-pro"), "--format", "json"]
    cmd = [exe, "--mode", "accept-edits", "--sandbox", "--output-format", "stream-json"]
    if prompt is not None:  # agy's print mode ignores stdin, so its prompt is a flag value
        cmd.append("-p=" + prompt)
    return cmd


def _user_env(name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0]) or None
    except OSError:
        return None


_SECRET_NAME = re.compile(r"(_API_KEY|_TOKEN)$|SECRET|PASSWORD", re.I)


def job_env(agent: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}
    if agent == "opencode":
        for name in ("DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
            value = _user_env(name)
            if value:
                env[name] = value
    return env


def extract_summary(lines: list[str]) -> str:
    """Last assistant text from any of the four CLIs' JSON event streams, else the log tail."""
    last = None
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if o.get("type") == "result" and isinstance(o.get("result"), str):  # Claude Code
            last = o["result"]
        elif o.get("event") == "result" and isinstance(o.get("result"), dict):  # agy
            last = o["result"].get("response") or last
        elif o.get("type") == "item.completed" and (o.get("item") or {}).get("type") == "agent_message":  # Codex
            last = o["item"].get("text") or last
        elif o.get("type") == "text" and isinstance(o.get("part"), dict):  # OpenCode
            last = o["part"].get("text") or last
    if last:
        return str(last).strip()
    return "\n".join(l.rstrip() for l in lines[-40:]).strip()


class JobStore:
    def __init__(self, path: Path, log_dir: Path):
        self.path, self.log_dir = Path(path), Path(log_dir)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with self._db() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, conversation_id TEXT, agent TEXT NOT NULL,
                folder TEXT NOT NULL, goal TEXT NOT NULL, status TEXT NOT NULL, proposed_by TEXT, approved_by TEXT,
                created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, exit_code INTEGER, summary TEXT,
                pid INTEGER, agent_version TEXT);
            """)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def log_path(self, jid: str) -> Path:
        return self.log_dir / f"{jid}.log"

    def create(self, conversation_id: str | None, agent: str, folder: str, goal: str, proposed_by: str) -> dict:
        if agent not in AGENTS:
            raise ValueError("unknown agent")
        goal = str(goal or "").strip()
        if not goal or len(goal) > MAX_GOAL:
            raise ValueError(f"goal must be 1 to {MAX_GOAL} characters")
        jid = str(uuid.uuid4())
        with self.lock, self._db() as db:
            db.execute("INSERT INTO jobs(id,conversation_id,agent,folder,goal,status,proposed_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (jid, conversation_id, agent, folder, goal, "proposed", str(proposed_by)[:80], now()))
        return self.get(jid)

    def get(self, jid: str) -> dict | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            return dict(r) if r else None

    def list(self, limit: int = 30) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM jobs WHERE status IN ('proposed','approved','running') OR id IN "
                "(SELECT id FROM jobs ORDER BY created_at DESC LIMIT ?) ORDER BY created_at DESC", (limit,))]

    def set(self, jid: str, **fields: Any) -> None:
        allowed = {"started_at", "ended_at", "exit_code", "summary", "pid", "agent_version", "approved_by"}
        cols = {k: v for k, v in fields.items() if k in allowed}
        if not cols:
            return
        with self.lock, self._db() as db:
            db.execute(f"UPDATE jobs SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), jid))

    def transition(self, jid: str, from_status: str, to_status: str, **fields: Any) -> bool:
        """Atomic compare-and-set of the status; extra fields are written in the same update."""
        if to_status not in _STATUSES:
            raise ValueError("bad status")
        allowed = {"started_at", "ended_at", "exit_code", "summary", "pid", "approved_by"}
        cols = {k: v for k, v in fields.items() if k in allowed}
        sets = ", ".join(["status=?"] + [k + "=?" for k in cols])
        with self.lock, self._db() as db:
            cur = db.execute(f"UPDATE jobs SET {sets} WHERE id=? AND status=?", (to_status, *cols.values(), jid, from_status))
            return cur.rowcount == 1

    def next_approved(self) -> dict | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM jobs WHERE status='approved' ORDER BY created_at LIMIT 1").fetchone()
            return dict(r) if r else None

    def running_count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]

    def mark_interrupted(self) -> None:
        with self.lock, self._db() as db:
            db.execute("UPDATE jobs SET status='failed', ended_at=?, summary='interrupted: AI2 restarted while this job was running' "
                       "WHERE status='running'", (now(),))


class JobRunner:
    def __init__(self, store: JobStore, cfg_loader: Callable[[], dict], on_finish: Callable[[dict], None],
                 launcher: Callable[..., Any] = subprocess.Popen, poll_s: float = 2.0):
        self.store, self.cfg_loader, self.on_finish, self.launcher, self.poll_s = store, cfg_loader, on_finish, launcher, poll_s
        self._procs: dict[str, Any] = {}
        self._cancelled: set[str] = set()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.store.mark_interrupted()
        self._thread = threading.Thread(target=self._loop, name="ai2-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for jid in list(self._procs):
            self.cancel(jid)

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                cfg = self.cfg_loader()
                if self.store.running_count() >= int(cfg.get("job_concurrency", 1)):
                    continue
                job = self.store.next_approved()
                if job and self.store.transition(job["id"], "approved", "running", started_at=now()):
                    threading.Thread(target=self._run, args=(job, cfg), daemon=True).start()
            except Exception:  # the loop must survive a bad row or a locked DB
                continue

    def _finish(self, jid: str, status: str, **fields: Any) -> None:
        self.store.transition(jid, "running", status, ended_at=now(), **fields)
        job = self.store.get(jid)
        try:
            self.on_finish(job)
        except Exception:
            pass

    def _run(self, job: dict, cfg: dict) -> None:
        jid, agent = job["id"], job["agent"]
        tail: collections.deque[str] = collections.deque(maxlen=400)
        log = self.store.log_path(jid)
        try:
            folder = check_folder(job["folder"], cfg)
            prompt = PREAMBLE.format(folder=folder) + job["goal"]
            cmd = build_command(agent, folder, cfg, prompt=prompt if agent == "agy" else None)
            proc = self.launcher(cmd, cwd=folder, env=job_env(agent), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        except Exception as e:
            return self._finish(jid, "failed", summary=f"could not start {agent}: {type(e).__name__}: {str(e)[:300]}")
        with self._lock:
            self._procs[jid] = proc
        self.store.set(jid, pid=proc.pid)
        timer = threading.Timer(float(cfg.get("job_timeout_min", 60)) * 60, self._timeout, args=(jid,))
        timer.daemon = True
        timer.start()
        try:
            try:
                if agent != "agy":
                    proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass
            written = 0
            with open(log, "ab") as fh:
                for raw in iter(proc.stdout.readline, b""):
                    line = raw.decode("utf-8", "replace")
                    tail.append(line)
                    if written < LOG_CAP:
                        fh.write(raw)
                        fh.flush()
                        written += len(raw)
            rc = proc.wait()
        finally:
            timer.cancel()
            try:
                proc.stdout.close()
            except Exception:
                pass
            with self._lock:
                self._procs.pop(jid, None)
        summary = extract_summary(list(tail))[:4000]
        if jid in self._cancelled:
            self._cancelled.discard(jid)
            reason = getattr(self, "_reason", {}).pop(jid, "cancelled by the user")
            return self._finish(jid, "cancelled" if reason == "cancelled by the user" else "failed",
                                exit_code=rc, summary=f"{reason}.\n{summary}"[:4000])
        self._finish(jid, "done" if rc == 0 else "failed", exit_code=rc, summary=summary)

    def _kill(self, jid: str) -> bool:
        with self._lock:
            proc = self._procs.get(jid)
        if not proc:
            return False
        self._cancelled.add(jid)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        return True

    def _timeout(self, jid: str) -> None:
        self._reason = getattr(self, "_reason", {})
        self._reason[jid] = "timed out"
        self._kill(jid)

    def cancel(self, jid: str) -> bool:
        if self._kill(jid):
            return True
        for status in ("proposed", "approved"):
            if self.store.transition(jid, status, "cancelled", ended_at=now(), summary="cancelled before it started"):
                return True
        return False

    def log_tail(self, jid: str, lines: int = 200) -> list[str]:
        p = self.store.log_path(jid)
        if not p.exists():
            return []
        with open(p, "rb") as fh:
            fh.seek(max(0, p.stat().st_size - 256 * 1024))
            data = fh.read().decode("utf-8", "replace").splitlines()
        return data[-lines:]
