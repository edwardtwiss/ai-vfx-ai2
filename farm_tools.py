"""Built-in read-only farm and Deadline status tools for the AI2 front desk.

Zero model-supplied arguments, fixed argv, no shell, short timeouts, brief cache,
and strictly whitelisted/truncated fields so untrusted job names never carry raw
metadata or secrets back into the model context.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FARMPOWER_DIR = Path(r"C:\Farm\tools\farmpower")
FARMPOWER_SCRIPT = FARMPOWER_DIR / "Set-NodePower.ps1"
DEADLINE = Path(r"C:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe")
KNOWN_WORKERS = ("GEM12", "MS02", "ROME2D16-2T", "LegionPro7i", "MZ32-AR0", "BEAST1", "KNPAU-16")
CACHE_TTL_S = 20.0

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "farm_power_status",
            "description": (
                "Read-only status of all farm nodes (BMC Redfish/IPMI power state, SSH reachability, "
                "and Deadline Worker state). Takes no parameters and makes no changes."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "farm_deadline_status",
            "description": (
                "Read-only Deadline summary: current Worker states/groups and active or recent jobs "
                "(whitelisted fields only). Takes no parameters and makes no changes."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_text(value: Any, limit: int = 80) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    return text[:limit]


def _deadline_env() -> dict[str, str]:
    sensitive = re.compile(r"(?i)(key|token|password|secret|credential|auth|cookie)")
    return {k: v for k, v in os.environ.items() if not sensitive.search(k)}


def _cached(key: str, loader) -> dict[str, Any]:
    now_m = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry and now_m - entry[0] < CACHE_TTL_S:
            return entry[1]
    data = loader()
    with _cache_lock:
        _cache[key] = (time.monotonic(), data)
    return data


def _read_power_status() -> dict[str, Any]:
    if not FARMPOWER_SCRIPT.is_file():
        return {"ok": False, "error": "farmpower script not found", "checked_at_utc": _utc_now()}
    ps_cmd = f"& '{FARMPOWER_SCRIPT}' -Node all -Action Status | ConvertTo-Json -Compress"
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            cwd=str(FARMPOWER_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=65,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "farmpower status timed out", "checked_at_utc": _utc_now()}
    except OSError as exc:
        return {"ok": False, "error": f"farmpower launch failed ({type(exc).__name__})", "checked_at_utc": _utc_now()}

    if proc.returncode != 0:
        return {"ok": False, "error": f"farmpower exited {proc.returncode}", "checked_at_utc": _utc_now()}

    raw_rows: Any = None
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith("[") or line.startswith("{"):
            try:
                raw_rows = json.loads(line)
                break
            except ValueError:
                continue
    if raw_rows is None:
        return {"ok": False, "error": "unparseable farmpower output", "checked_at_utc": _utc_now()}
    if isinstance(raw_rows, dict):
        raw_rows = [raw_rows]
    nodes = [
        {
            "node": _clean_text(r.get("Node"), 32),
            "method": _clean_text(r.get("Method"), 40),
            "power": _clean_text(r.get("Power"), 16),
            "ssh": bool(r.get("SSH")),
            "worker": _clean_text(r.get("Worker"), 24),
        }
        for r in raw_rows
        if isinstance(r, dict)
    ]
    return {"ok": True, "checked_at_utc": _utc_now(), "nodes": nodes}


def _read_slave(name: str, env: dict[str, str]) -> dict[str, Any]:
    res = subprocess.run(
        [str(DEADLINE), "-GetSlave", name],
        capture_output=True, text=True, timeout=8, check=False, shell=False, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        return {"name": name, "state": "Unknown"}
    vals: dict[str, str] = {}
    for line in res.stdout.splitlines():
        k, sep, v = line.partition("=")
        if sep and k in {"SlaveState", "SlaveStatus", "GroupsString", "SlaveEnabled", "CurrentJobName"}:
            vals[k] = v.strip()
    return {
        "name": name,
        "state": _clean_text(vals.get("SlaveState") or vals.get("SlaveStatus") or "Unknown", 24),
        "enabled": vals.get("SlaveEnabled") == "True",
        "groups": [_clean_text(g, 24) for g in vals.get("GroupsString", "").split(",") if g.strip()][:12],
        "current_job": _clean_text(vals.get("CurrentJobName"), 60),
    }


def _read_job(job_id: str, env: dict[str, str]) -> dict[str, Any] | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,48}", job_id):
        return None
    res = subprocess.run(
        [str(DEADLINE), "-GetJobDetails", job_id],
        capture_output=True, text=True, timeout=8, check=False, shell=False, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        return None
    info: dict[str, str] = {}
    tasks: dict[str, int] = {}
    in_tasks = False
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if stripped == "Task States":
            in_tasks = True
            continue
        if ":" not in stripped:
            continue
        k, _, v = stripped.partition(":")
        k, v = k.strip(), v.strip()
        if in_tasks and k in {"Completed", "Failed", "Pending", "Queued", "Rendering", "Suspended"}:
            try:
                tasks[k.lower()] = int(v)
            except ValueError:
                pass
        elif not in_tasks and k in {"ID", "Name", "Status", "Plugin", "Frames", "Progress", "Errors"}:
            info[k] = v
    if not info:
        return None
    return {
        "id": _clean_text(info.get("ID") or job_id, 32),
        "name": _clean_text(info.get("Name"), 80),
        "status": _clean_text(info.get("Status"), 24),
        "plugin": _clean_text(info.get("Plugin"), 24),
        "frames": _clean_text(info.get("Frames"), 40),
        "progress": _clean_text(info.get("Progress"), 32),
        "errors": _clean_text(info.get("Errors"), 12),
        "tasks": tasks,
    }


def _read_deadline_status() -> dict[str, Any]:
    if not DEADLINE.is_file():
        return {"ok": False, "error": "Deadline CLI not installed", "checked_at_utc": _utc_now()}
    env = _deadline_env()
    try:
        names_res = subprocess.run(
            [str(DEADLINE), "-GetSlaveNames"],
            capture_output=True, text=True, timeout=8, check=False, shell=False, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if names_res.returncode != 0:
            return {"ok": False, "error": "Deadline slave query failed", "checked_at_utc": _utc_now()}
        names = [line.strip() for line in names_res.stdout.splitlines() if line.strip() in KNOWN_WORKERS]
        active_res = subprocess.run(
            [str(DEADLINE), "-GetJobsFilter", "status=Active"],
            capture_output=True, text=True, timeout=8, check=False, shell=False, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        active_ids = [line.strip() for line in active_res.stdout.splitlines() if line.strip()] if active_res.returncode == 0 else []
        recent_ids: list[str] = []
        if len(active_ids) < 5:
            ids_res = subprocess.run(
                [str(DEADLINE), "-GetJobIds"],
                capture_output=True, text=True, timeout=8, check=False, shell=False, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if ids_res.returncode == 0:
                all_ids = [line.strip() for line in ids_res.stdout.splitlines() if line.strip()]
                recent_ids = [jid for jid in reversed(all_ids[-8:]) if jid not in active_ids][: 5 - len(active_ids)]
        job_ids = (active_ids[:10] + recent_ids)[:10]

        with ThreadPoolExecutor(max_workers=4) as pool:
            worker_futs = [pool.submit(_read_slave, n, env) for n in names]
            job_futs = [pool.submit(_read_job, jid, env) for jid in job_ids]
            workers = [f.result(timeout=10) for f in worker_futs]
            jobs = [j for j in (f.result(timeout=10) for f in job_futs) if j]
        return {
            "ok": True,
            "checked_at_utc": _utc_now(),
            "workers": workers,
            "active_job_count": len(active_ids),
            "jobs": jobs,
        }
    except Exception as exc:
        return {"ok": False, "error": f"Deadline query failed ({type(exc).__name__})", "checked_at_utc": _utc_now()}


def call_tool(name: str) -> str:
    if name == "farm_power_status":
        return json.dumps(_cached("power", _read_power_status), ensure_ascii=False)
    if name == "farm_deadline_status":
        return json.dumps(_cached("deadline", _read_deadline_status), ensure_ascii=False)
    raise ValueError(f"unknown farm tool: {name}")
