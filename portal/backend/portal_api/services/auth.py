"""Users, roles, permissions and sessions.

Roles (presets; the admin can still adjust single permissions per user in the admin panel):
    admin      everything, incl. the admin panel (users, permissions, clients, activity log)
    superuser  select + create, alter, delete (+ execute runs)
    user       select only: can view everything, cannot create, change, delete or run

Passwords: PBKDF2-HMAC-SHA256, 260 000 iterations, 16-byte salt (stdlib only).
Sessions: random 256-bit token in an httpOnly cookie; only its SHA-256 is stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..errors import ApiError
from ..repository import Repository
from .common import new_id, now

PERMISSIONS = ("create", "alter", "delete", "execute")
ROLES = ("admin", "superuser", "user")
ROLE_PRESETS: Dict[str, Dict[str, bool]] = {
    "admin": {p: True for p in PERMISSIONS},
    "superuser": {"create": True, "alter": True, "delete": True, "execute": True},
    "user": {p: False for p in PERMISSIONS},
}
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _email(value) -> "str | None":
    v = (value or "").strip()
    if v and not EMAIL.match(v):
        raise ApiError(422, "VALIDATION_FAILED", f"'{v}' is not an e-mail address.")
    return v or None
ITERATIONS = 260_000
MAX_FAILURES, LOCK_SECONDS = 5, 300
PUBLIC = ("id", "username", "displayName", "email", "role", "permissions", "active", "mustChangePassword",
          "createdAt", "updatedAt", "lastLoginAt", "lastLoginIp")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:
        return False


def check_password_policy(password: str, username: str = "") -> None:
    if len(password or "") < 8:
        raise ApiError(422, "WEAK_PASSWORD", "The password must have at least 8 characters.")
    if username and password.lower() == username.lower():
        raise ApiError(422, "WEAK_PASSWORD", "The password must not be the same as the user name.")
    if not (re.search(r"[A-Za-z]", password) and re.search(r"[0-9]", password)):
        raise ApiError(422, "WEAK_PASSWORD", "The password must contain letters and digits.")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_user(u: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: u.get(k) for k in PUBLIC}
    out["permissions"] = effective_permissions(u)
    return out


def effective_permissions(u: Dict[str, Any]) -> Dict[str, bool]:
    if u.get("role") == "admin":
        return dict(ROLE_PRESETS["admin"])
    perms = u.get("permissions") or ROLE_PRESETS.get(u.get("role", "user"), ROLE_PRESETS["user"])
    return {p: bool(perms.get(p)) for p in PERMISSIONS}


def can(u: Dict[str, Any], *perms: str) -> bool:
    """True when the user holds at least one of `perms` ('admin' = admin role)."""
    if u.get("role") == "admin":
        return True
    eff = effective_permissions(u)
    return any(p != "admin" and eff.get(p) for p in perms)


class AuthService:
    def __init__(self, repo: Repository, session_hours: int = 12):
        self._repo = repo
        self._hours = session_hours
        self._failures: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ users
    def setup_required(self) -> bool:
        return not self._repo.list("users")

    def _by_username(self, username: str) -> Optional[Dict[str, Any]]:
        u = (username or "").strip().lower()
        return self._repo.find_one("users", lambda x: x["username"] == u)

    def get(self, user_id: str) -> Dict[str, Any]:
        u = self._repo.get("users", user_id)
        if not u:
            raise ApiError(404, "NOT_FOUND", "User not found.")
        return u

    def list_users(self) -> List[Dict[str, Any]]:
        return [public_user(u) for u in sorted(self._repo.list("users"), key=lambda u: u["username"])]

    def create_user(self, data: Dict[str, Any], password: str) -> Dict[str, Any]:
        username = (data.get("username") or "").strip().lower()
        if not USERNAME.match(username):
            raise ApiError(422, "VALIDATION_FAILED", "User name: 3–40 characters, a–z, 0–9, '.', '_' or '-'.")
        if self._by_username(username):
            raise ApiError(409, "CONFLICT", f"User '{username}' already exists.")
        role = data.get("role") or "user"
        if role not in ROLES:
            raise ApiError(422, "VALIDATION_FAILED", f"Unknown role '{role}'.")
        check_password_policy(password, username)
        ts = now()
        u = {"id": new_id("usr"), "username": username, "displayName": (data.get("displayName") or username).strip(),
             "email": _email(data.get("email")), "role": role,
             "permissions": self._perms(role, data.get("permissions")), "active": bool(data.get("active", True)),
             "mustChangePassword": bool(data.get("mustChangePassword", False)), "passwordHash": hash_password(password),
             "createdAt": ts, "updatedAt": ts, "lastLoginAt": None, "lastLoginIp": None}
        self._repo.insert("users", u)
        return public_user(u)

    @staticmethod
    def _perms(role: str, given: Optional[Dict[str, Any]]) -> Dict[str, bool]:
        base = dict(ROLE_PRESETS[role])
        if role != "admin" and given:
            base.update({p: bool(given.get(p)) for p in PERMISSIONS if p in given})
        return base

    def update_user(self, user_id: str, data: Dict[str, Any], actor: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        old = self.get(user_id)
        role = data.get("role", old["role"])
        if role not in ROLES:
            raise ApiError(422, "VALIDATION_FAILED", f"Unknown role '{role}'.")
        active = bool(data.get("active", old["active"]))
        if old["id"] == actor["id"] and (role != "admin" or not active):
            raise ApiError(409, "SELF_LOCKOUT", "You cannot remove your own admin role or deactivate yourself.")
        if old["role"] == "admin" and (role != "admin" or not active) and self._active_admins() <= 1:
            raise ApiError(409, "LAST_ADMIN", "At least one active administrator must remain.")
        changes = {"displayName": (data.get("displayName") or old["displayName"]).strip(),
                   "email": _email(data.get("email")) if "email" in data else old.get("email"),
                   "role": role, "active": active,
                   "permissions": self._perms(role, data.get("permissions") if "permissions" in data else
                                              (old.get("permissions") if role == old["role"] else None)),
                   "updatedAt": now()}
        new = self._repo.update("users", user_id, changes)
        if not active:
            self.revoke_sessions(user_id)
        return public_user(old), public_user(new)

    def set_password(self, user_id: str, password: str, must_change: bool) -> Dict[str, Any]:
        u = self.get(user_id)
        check_password_policy(password, u["username"])
        new = self._repo.update("users", user_id, {"passwordHash": hash_password(password),
                                                   "mustChangePassword": must_change, "updatedAt": now()})
        self.revoke_sessions(user_id)
        return public_user(new)

    def change_own_password(self, user: Dict[str, Any], current: str, new: str) -> None:
        if not verify_password(current or "", user["passwordHash"]):
            raise ApiError(403, "WRONG_PASSWORD", "The current password is not correct.")
        if current == new:
            raise ApiError(422, "WEAK_PASSWORD", "The new password must differ from the current one.")
        check_password_policy(new, user["username"])
        self._repo.update("users", user["id"], {"passwordHash": hash_password(new), "mustChangePassword": False,
                                                "updatedAt": now()})

    def delete_user(self, user_id: str, actor: Dict[str, Any]) -> Dict[str, Any]:
        u = self.get(user_id)
        if u["id"] == actor["id"]:
            raise ApiError(409, "SELF_LOCKOUT", "You cannot delete your own account.")
        if u["role"] == "admin" and u["active"] and self._active_admins() <= 1:
            raise ApiError(409, "LAST_ADMIN", "At least one active administrator must remain.")
        self.revoke_sessions(user_id)
        self._repo.delete("users", user_id)
        return public_user(u)

    def _active_admins(self) -> int:
        return len(self._repo.list("users", lambda u: u["role"] == "admin" and u["active"]))

    # ------------------------------------------------------------ sessions
    def _locked(self, key: str) -> bool:
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if time.time() - t < LOCK_SECONDS]
            self._failures[key] = recent
            return len(recent) >= MAX_FAILURES

    def _fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.time())

    def login(self, username: str, password: str, ip: str, user_agent: str) -> Tuple[Dict[str, Any], str]:
        key = f"{(username or '').strip().lower()}|{ip}"
        if self._locked(key):
            raise ApiError(429, "LOCKED_OUT", "Too many failed sign-ins. Try again in 5 minutes.")
        u = self._by_username(username)
        if not u or not verify_password(password or "", u["passwordHash"]):
            self._fail(key)
            raise ApiError(401, "BAD_CREDENTIALS", "User name or password is not correct.")
        if not u["active"]:
            raise ApiError(403, "USER_INACTIVE", "This user is deactivated. Ask an administrator.")
        with self._lock:
            self._failures.pop(key, None)
        token = secrets.token_urlsafe(32)
        ts = datetime.now(timezone.utc)
        self._repo.insert("sessions", {"id": _token_hash(token), "userId": u["id"], "createdAt": now(),
                                       "expiresAt": (ts + timedelta(hours=self._hours)).isoformat(),
                                       "lastSeenAt": now(), "ip": ip, "userAgent": (user_agent or "")[:200]})
        u = self._repo.update("users", u["id"], {"lastLoginAt": now(), "lastLoginIp": ip})
        self._purge_expired()
        return u, token

    def session_user(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        s = self._repo.get("sessions", _token_hash(token))
        if not s:
            return None
        if datetime.fromisoformat(s["expiresAt"]) < datetime.now(timezone.utc):
            self._repo.delete("sessions", s["id"])
            return None
        u = self._repo.get("users", s["userId"])
        if not u or not u["active"]:
            return None
        return u

    def logout(self, token: Optional[str]) -> None:
        if token:
            self._repo.delete("sessions", _token_hash(token))

    def revoke_sessions(self, user_id: str) -> None:
        for s in self._repo.list("sessions", lambda s: s["userId"] == user_id):
            self._repo.delete("sessions", s["id"])

    def _purge_expired(self) -> None:
        cutoff = datetime.now(timezone.utc)
        for s in self._repo.list("sessions", lambda s: datetime.fromisoformat(s["expiresAt"]) < cutoff):
            self._repo.delete("sessions", s["id"])
