"""Write-only secret handling.

A connection record never holds a password, only a `secretRef`:

    env:<VAR>        password read from the PICFARE .env / process env (connections seeded from .env)
    keyring:<id>     password saved in the OS credential store via `keyring`
                     (Windows Credential Manager on Windows), service "PICFARE-Portal"

Later, a Vault-backed store can add `vault:<path>` without touching the API.
Secrets are never logged and never returned by any endpoint.
"""
from __future__ import annotations

import os

from .errors import ApiError


class SecretStore:
    def __init__(self, keyring_service: str, backend=None):
        self._service = keyring_service
        self._backend = backend  # injectable for tests

    def _keyring(self):
        if self._backend is not None:
            return self._backend
        try:
            import keyring  # type: ignore
            from keyring.backends import fail  # type: ignore
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise ApiError(
                500, "SECRET_STORE_UNAVAILABLE", "No secret store is available to save the password.",
                "Install it with: pip install keyring (uses Windows Credential Manager).",
            ) from exc
        if isinstance(keyring.get_keyring(), fail.Keyring):  # pragma: no cover
            raise ApiError(
                500, "SECRET_STORE_UNAVAILABLE", "No secret store is available to save the password.",
                "keyring found no usable backend on this machine. On Windows it uses Credential Manager.",
            )
        return keyring

    def put(self, connection_id: str, password: str) -> str:
        self._keyring().set_password(self._service, connection_id, password)
        return f"keyring:{connection_id}"

    def get(self, ref: str | None) -> str | None:
        if not ref:
            return None
        kind, _, key = ref.partition(":")
        if kind == "env":
            return os.getenv(key)
        if kind == "keyring":
            return self._keyring().get_password(self._service, key)
        raise ApiError(500, "SECRET_REF_INVALID", "The connection points to an unknown secret store.",
                       f"Unsupported secret reference type '{kind}'.")

    def delete(self, ref: str | None) -> None:
        if not ref or not ref.startswith("keyring:"):
            return
        try:
            self._keyring().delete_password(self._service, ref.split(":", 1)[1])
        except Exception:  # already gone, or backend refuses — nothing secret leaks either way
            pass

    def has(self, ref: str | None) -> bool:
        try:
            return bool(self.get(ref))
        except ApiError:
            return False
