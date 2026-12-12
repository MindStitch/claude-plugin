"""Settings: environment variables first, then ``~/.mindstitch/config.json``, then defaults.

- Server used by ``login``: ``MINDSTITCH_SERVER``, config ``server``, default
  http://127.0.0.1:8000 (``login --server`` saves it to the config).
- Send the agent's final message: ``MINDSTITCH_SEND_AGENT_MESSAGE``, config
  ``send_agent_message``, default false (nothing on the server uses it before M3).
- Turn everything off: ``MINDSTITCH_DISABLED=1``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mindstitch import store

DEFAULT_SERVER = "http://127.0.0.1:8000"
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def config_path() -> Path:
    return store.home() / "config.json"


def load_config() -> dict[str, Any]:
    data = store.read_json(config_path(), {})
    return data if isinstance(data, dict) else {}


def save_config(**values: Any) -> None:
    data = load_config()
    data.update(values)
    store.write_json(config_path(), data)


def _flag(env: str, key: str, default: bool) -> bool:
    raw = os.environ.get(env, "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    value = load_config().get(key)
    return value if isinstance(value, bool) else default


def disabled() -> bool:
    return os.environ.get("MINDSTITCH_DISABLED", "").strip().lower() in _TRUE


def send_agent_message() -> bool:
    return _flag("MINDSTITCH_SEND_AGENT_MESSAGE", "send_agent_message", False)


def default_server() -> str:
    server = os.environ.get("MINDSTITCH_SERVER") or load_config().get("server") or DEFAULT_SERVER
    return normalize_server(str(server))


def normalize_server(url: str) -> str:
    return url.strip().rstrip("/")


def server_problem(url: str) -> str | None:
    """Why ``url`` can't be used as a server, or None. Plain HTTP only for this computer."""
    from urllib.parse import urlsplit  # here, not at the top: hooks import this module

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return f"{url!r} is not a server URL. Use something like https://mindstitch.example.com"
    if parts.username or parts.password or parts.query or parts.fragment:
        return "The server URL must not contain a user name, password, query or fragment."
    if (
        parts.scheme == "http"
        and parts.hostname not in _LOCAL_HOSTS
        and os.environ.get("MINDSTITCH_ALLOW_INSECURE", "").strip().lower() not in _TRUE
    ):
        return (
            f"{url} uses plain HTTP, which would send your token unencrypted. Use https://, "
            "or set MINDSTITCH_ALLOW_INSECURE=1 if you really mean it (test servers only)."
        )
    return None
