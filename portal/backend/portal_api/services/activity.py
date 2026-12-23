"""Activity (audit) log: who did what, when, and from which IP address.

Append-only through the API: there is no endpoint to edit or delete entries.
Never stores passwords or other secrets - callers pass only non-secret details.
"""
from __future__ import annotations

import ipaddress
from typing import Any, Dict, Iterable, List, Optional

from fastapi import Request

from ..repository import Repository
from .common import new_id, now

SECRET_KEYS = {"password", "passwd", "secret", "secretref", "token", "passwordhash"}


def client_ip(request: Request, trusted_proxies: Iterable[str] = ("127.0.0.1", "::1")) -> str:
    """The user's IP. X-Forwarded-For is honoured only when the direct peer is a trusted proxy
    (the Vite dev server / reverse proxy on this machine), so it cannot be spoofed from outside."""
    peer = request.client.host if request.client else ""
    if peer in set(trusted_proxies):
        fwd = request.headers.get("x-forwarded-for", "")
        for part in fwd.split(","):
            cand = part.strip()
            try:
                ipaddress.ip_address(cand)
                return cand
            except ValueError:
                continue
    return peer or "unknown"


def _scrub(d: Any) -> Any:
    if isinstance(d, dict):
        return {k: ("***" if k.lower() in SECRET_KEYS else _scrub(v)) for k, v in d.items()}
    if isinstance(d, list):
        return [_scrub(x) for x in d]
    return d


class ActivityLog:
    def __init__(self, repo: Repository, trusted_proxies: Iterable[str]):
        self._repo = repo
        self._trusted = tuple(trusted_proxies)

    def ip(self, request: Request) -> str:
        return client_ip(request, self._trusted)

    def record(self, request: Optional[Request], user: Optional[Dict[str, Any]], action: str, *,
               entity_type: Optional[str] = None, entity_id: Optional[str] = None, entity_name: Optional[str] = None,
               details: Optional[Dict[str, Any]] = None, outcome: str = "success",
               username: Optional[str] = None) -> Dict[str, Any]:
        entry = {
            "id": new_id("act"), "ts": now(), "action": action, "outcome": outcome,
            "userId": (user or {}).get("id"), "username": (user or {}).get("username") or username,
            "displayName": (user or {}).get("displayName") or username,
            "ip": self.ip(request) if request is not None else "system",
            "userAgent": (request.headers.get("user-agent", "")[:200] if request is not None else ""),
            "entityType": entity_type, "entityId": entity_id, "entityName": entity_name,
            "details": _scrub(details or {}),
        }
        self._repo.insert("activity", entry)
        return entry

    def list(self, *, q: str = "", action: str = "", user_id: str = "", entity_type: str = "", outcome: str = "",
             date_from: str = "", date_to: str = "", offset: int = 0, limit: int = 50) -> Dict[str, Any]:
        ql = (q or "").lower()

        def keep(e: Dict[str, Any]) -> bool:
            if action and not e["action"].startswith(action):
                return False
            if user_id and e.get("userId") != user_id:
                return False
            if entity_type and e.get("entityType") != entity_type:
                return False
            if outcome and e.get("outcome") != outcome:
                return False
            if date_from and e["ts"][:10] < date_from:
                return False
            if date_to and e["ts"][:10] > date_to:
                return False
            if ql and ql not in " ".join(str(e.get(k) or "") for k in
                                         ("action", "username", "displayName", "ip", "entityName", "entityId")).lower():
                return False
            return True

        # newest first; entries within the same second keep their recorded order (newest first)
        rows: List[Dict[str, Any]] = sorted(reversed(self._repo.list("activity", keep)), key=lambda e: e["ts"],
                                            reverse=True)
        limit = max(1, min(int(limit or 50), 500))
        return {"items": rows[offset:offset + limit], "total": len(rows), "offset": offset, "limit": limit}
