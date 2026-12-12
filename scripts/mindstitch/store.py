"""Local files: where they live and how they are written.

Everything lives in ``~/.mindstitch`` (``MINDSTITCH_HOME`` overrides it, for tests):

    config.json          settings (server, send_agent_message)
    credentials.json     the device token, readable only by you
    sessions/<id>.jsonl  edits collected during the current turn (already redacted)
    outbox/*.json        sealed turns waiting to be sent (the offline queue)
    state/<key>.json     small status values (hook last runs, signed-out notice, ...)
    paused/              pause markers for sessions and projects
    logs/mindstitch.log  quiet log, no code in it

Several processes (hooks, the background sender, commands) touch these files at once, so each
value is its own file and every write is atomic (temporary file + rename).
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any


def home() -> Path:
    override = os.environ.get("MINDSTITCH_HOME")
    return Path(override) if override else Path.home() / ".mindstitch"


def ensure_dir(path: Path) -> Path:
    """Create ``path`` (and parents) readable only by the user on Unix."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def replace(src: Path, dst: Path) -> None:
    """``os.replace`` that retries briefly: on Windows it fails while another process has the
    target open."""
    for attempt in range(10):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.02)


def write_text_atomic(path: Path, text: str, *, private: bool = False) -> None:
    ensure_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    mode = 0o600 if private else 0o644
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if private and os.name != "nt":
            os.chmod(tmp, 0o600)
        replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def write_json(path: Path, data: Any, *, private: bool = False) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=1), private=private)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


# --- small status values -------------------------------------------------------------------


def _state_path(key: str) -> Path:
    return home() / "state" / f"{key}.json"


def get_state(key: str, default: Any = None) -> Any:
    return read_json(_state_path(key), default)


def set_state(key: str, value: Any) -> None:
    if value is None:
        remove(_state_path(key))
    else:
        write_json(_state_path(key), value)
