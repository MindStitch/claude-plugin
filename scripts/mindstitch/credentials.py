"""The device token, in ``~/.mindstitch/credentials.json``.

On Unix the file is created with mode 0600 inside a 0700 folder. On Windows it lives in your
profile folder, which only you (and administrators) can read. The OS keychain comes later.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

from mindstitch import store

# The server's format: ms_<org id hex>_<43 url-safe characters>.
TOKEN_RE = re.compile(r"^ms_[0-9a-f]{32}_[A-Za-z0-9_-]{43}$")


class Credentials:
    # A plain class, not a dataclass: hooks import this, and dataclasses is slow to import.
    def __init__(
        self, server: str, token: str, email: str = "", org: dict[str, Any] | None = None
    ) -> None:
        self.server = server
        self.token = token
        self.email = email
        self.org: dict[str, Any] = org or {}

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Credentials) and self.as_dict() == other.as_dict()

    __hash__ = None  # type: ignore[assignment]

    def as_dict(self) -> dict[str, Any]:
        return {"server": self.server, "token": self.token, "email": self.email, "org": self.org}

    @property
    def token_id(self) -> str:
        """A short fingerprint, to tie queued turns to this sign-in without storing the token."""
        return token_id(self.token)

    @property
    def org_name(self) -> str:
        return str(self.org.get("name") or self.org.get("slug") or "")


def token_id(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def path() -> Path:
    return store.home() / "credentials.json"


def load() -> Credentials | None:
    data = store.read_json(path())
    if not isinstance(data, dict):
        return None
    token = str(data.get("token") or "").strip()
    server = str(data.get("server") or "").strip()
    if not TOKEN_RE.match(token) or not server:
        return None
    org = data.get("org")
    return Credentials(
        server=server,
        token=token,
        email=str(data.get("email") or ""),
        org=org if isinstance(org, dict) else {},
    )


def save(creds: Credentials) -> None:
    if not TOKEN_RE.match(creds.token):
        raise ValueError("The server returned a token in an unexpected format.")
    store.ensure_dir(store.home())
    if os.name != "nt":
        os.chmod(store.home(), 0o700)
    store.write_json(path(), creds.as_dict(), private=True)


def delete() -> None:
    store.remove(path())


def permission_problem() -> str | None:
    """On Unix, the token file must not be readable by others."""
    if os.name == "nt":
        return None
    try:
        mode = stat.S_IMODE(os.stat(path()).st_mode)
    except OSError:
        return None
    if mode & 0o077:
        return f"{path()} is readable by other users (mode {mode:o}). Fix: chmod 600 {path()}"
    return None
