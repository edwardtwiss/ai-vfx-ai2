"""Shared role-to-model routing table loader for AI2, claude_bridge, and delegate."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
ROUTING_PATH = ROOT / "routing.json"

DEFAULTS: dict[str, str] = {
    "front_desk": "deepseek:deepseek-flash",
    "quick": "deepseek-flash",
    "research": "agy",
    "code": "codex",
    "shell": "opencode:deepseek/deepseek-chat",
    "bulk": "openrouter:~deepseek/deepseek-flash-latest",
    "review": "sonnet",
    "escalation": "sonnet",
    "escalation_deep": "opus",
}


def load_routing(path: Path = ROUTING_PATH) -> dict[str, str]:
    """Read routing.json as utf-8-sig; return {} if missing or invalid."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v).strip() for k, v in raw.items() if isinstance(v, str) and v.strip()}


def apply_routing(cfg: dict[str, Any], raw_config: dict[str, Any] | None = None,
                  routing: dict[str, str] | None = None) -> dict[str, Any]:
    """Merge routing roles into cfg where raw_config did not explicitly override them."""
    out = dict(cfg)
    explicit = raw_config or {}
    table = load_routing() if routing is None else routing
    mapping = {
        "front_desk": "default_model",
        "escalation": "claude_model",
        "escalation_deep": "claude_deep_model",
    }
    for role, key in mapping.items():
        if key not in explicit and table.get(role):
            out[key] = table[role]
    return out


def role_target(role: str, routing: dict[str, str] | None = None) -> str:
    table = dict(DEFAULTS)
    table.update(load_routing() if routing is None else routing)
    return table.get(role, "")
