"""Pause collection for one Claude Code session or for one project (until resumed).

Markers are files under ``~/.mindstitch/paused``. Session pauses older than 30 days are cleaned
up; project pauses stay until ``resume project``.
"""

from __future__ import annotations

import contextlib
import re
import time
from pathlib import Path

from mindstitch import project, store

SESSION_MAX_AGE = 30 * 24 * 3600


def _session_marker(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:100]
    return store.home() / "paused" / "sessions" / safe


def _project_marker(root: Path) -> Path:
    return store.home() / "paused" / "projects" / f"{project.key(root)}.json"


def pause_session(session_id: str) -> None:
    store.write_text_atomic(_session_marker(session_id), str(time.time()))
    _prune_sessions()


def resume_session(session_id: str) -> bool:
    marker = _session_marker(session_id)
    existed = marker.exists()
    store.remove(marker)
    return existed


def session_paused(session_id: str) -> bool:
    return bool(session_id) and _session_marker(session_id).exists()


def pause_project(root: Path) -> None:
    store.write_json(_project_marker(root), {"root": str(root), "at": time.time()})


def resume_project(root: Path) -> bool:
    marker = _project_marker(root)
    existed = marker.exists()
    store.remove(marker)
    return existed


def project_paused(root: Path) -> bool:
    return _project_marker(root).exists()


def is_paused(session_id: str, root: Path) -> bool:
    return session_paused(session_id) or project_paused(root)


def _prune_sessions() -> None:
    now = time.time()
    with contextlib.suppress(OSError):
        for marker in (store.home() / "paused" / "sessions").iterdir():
            with contextlib.suppress(OSError):
                if now - marker.stat().st_mtime > SESSION_MAX_AGE:
                    marker.unlink()
