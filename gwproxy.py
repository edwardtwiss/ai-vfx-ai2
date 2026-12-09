"""Allowlisted pass-through from AI2 to the gateway UI on 127.0.0.1:8766.

Only an exact allowlist of read and decision routes may be forwarded. AI2
forwards the caller's own ``Tailscale-User-Login`` and ``Cookie`` so the
gateway keeps doing every authorisation and approval check, adds its own
``X-Gateway-Request`` guard on writes, and passes the upstream status and
body through unchanged (including 409 for an already-decided approval).
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from typing import Mapping

_ID = r"[A-Za-z0-9_.:-]{1,128}"

# Exact allowlist from the plan: (method, path regex matched against the full path).
_ROUTES = [
    ("GET", r"api/workspace"),
    ("GET", r"api/tasks"),
    ("GET", rf"api/tasks/{_ID}"),
    ("GET", r"api/codex/approvals"),
    ("GET", r"api/codex/threads"),
    ("GET", rf"api/codex/threads/{_ID}"),
    ("POST", rf"api/tasks/{_ID}/approve"),
    ("POST", rf"api/tasks/{_ID}/reject"),
    ("POST", rf"api/codex/approvals/{_ID}/decision"),
    ("POST", rf"api/dispatches/{_ID}/approve"),
    ("POST", rf"api/conversations/{_ID}/messages"),
    ("POST", rf"api/conversations/{_ID}/dispatch"),
    ("PUT", r"api/preferences/reporting-level"),
]
_ROUTE_RES = [(method, re.compile(pattern)) for method, pattern in _ROUTES]

_FORWARD_HEADERS = ("Tailscale-User-Login", "Cookie", "Content-Type")


class GatewayUnavailable(Exception):
    """The gateway UI could not be reached (connection error or timeout)."""


def _header(headers: Mapping[str, str], name: str) -> str | None:
    if not headers:
        return None
    for key, value in headers.items():
        if str(key).lower() == name.lower() and value:
            return str(value)
    return None


def match(method: str, path: str) -> bool:
    """True when ``method`` and ``path`` are on the exact allowlist."""
    method = method.upper()
    if "%" in path or ".." in path:
        return False
    return any(m == method and rx.fullmatch(path) for m, rx in _ROUTE_RES)


def forward(method: str, path: str, headers: Mapping[str, str], body: bytes | None,
            base: str = "http://127.0.0.1:8766", timeout: int = 30) -> tuple[int, bytes, str]:
    """Forward one request to the gateway and return (status, body, content-type).

    4xx/5xx statuses and bodies pass through unchanged. A connection error or
    timeout raises :class:`GatewayUnavailable`.
    """
    method = method.upper()
    out: dict[str, str] = {}
    for name in _FORWARD_HEADERS:
        value = _header(headers, name)
        if value:
            out[name] = value
    if method in ("POST", "PUT"):
        out["X-Gateway-Request"] = "1"
    url = base.rstrip("/") + "/" + path
    req = urllib.request.Request(url, data=body or None, headers=out, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GatewayUnavailable(type(exc).__name__) from None
