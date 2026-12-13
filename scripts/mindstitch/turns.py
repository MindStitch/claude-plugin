"""Seal a turn: take the changes collected during it, build the ``/ingest`` body and put it in
the outbox. Local files only; the background sender does the network part.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mindstitch import collect, outbox, snapshot, store
from mindstitch.credentials import Credentials
from mindstitch.hunks import MAX_HUNKS
from mindstitch.log import log
from mindstitch.redaction import redact

MAX_CHANGES = 100
MAX_AGENT_MESSAGE = 4000
MAX_BODY_BYTES = 250_000  # the server answers 413 above 256 KB
STALE_SESSION_SECONDS = 3600


def take(session_file: Path) -> list[dict[str, Any]]:
    """Read and remove a session's collected changes (atomically: edits that arrive meanwhile go
    to a fresh file)."""
    claimed = session_file.with_name(f".{session_file.name}.{uuid.uuid4().hex}.sealing")
    try:
        store.replace(session_file, claimed)
    except OSError:
        return []
    changes: list[dict[str, Any]] = []
    try:
        with open(claimed, encoding="utf-8") as fh:
            for line in fh:
                with contextlib.suppress(ValueError):
                    item = json.loads(line)
                    if isinstance(item, dict):
                        changes.append(item)
    finally:
        store.remove(claimed)
    return changes


def _merge(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per file: a file edited several times in a turn sends all its hunks."""
    by_path: dict[str, dict[str, Any]] = {}
    for change in changes:
        path = str(change.get("path") or "")
        if not path:
            continue
        merged = by_path.get(path)
        if merged is None:
            by_path[path] = {
                "path": path[:500],
                "tool": change.get("tool") or "Edit",
                "language": str(change.get("language") or "")[:40],
                "hunks": list(change.get("hunks") or []),
            }
        else:
            merged["hunks"] = (merged["hunks"] + list(change.get("hunks") or []))[:MAX_HUNKS]
            merged["tool"] = change.get("tool") or merged["tool"]
    return list(by_path.values())[:MAX_CHANGES]


def body_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def drop_largest(payload: dict[str, Any]) -> str | None:
    """Remove the largest change (to get under the size limit). Returns its path."""
    changes = payload.get("changes") or []
    if not changes:
        return None
    largest = max(changes, key=lambda c: len(json.dumps(c, ensure_ascii=False)))
    changes.remove(largest)
    return str(largest.get("path"))


def fit(payload: dict[str, Any], limit: int = MAX_BODY_BYTES) -> list[str]:
    dropped: list[str] = []
    while body_size(payload) > limit and payload.get("changes"):
        path = drop_largest(payload)
        if path is not None:
            dropped.append(path)
    return dropped


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def build_payloads(
    session_id: str, changes: list[dict[str, Any]], agent_message: str
) -> list[dict[str, Any]]:
    """One ``/ingest`` body per project touched in the turn (almost always one)."""
    by_project: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        by_project.setdefault(str(change.get("project") or ""), []).append(change)
    message, message_redactions = redact(agent_message or "")
    message = message[:MAX_AGENT_MESSAGE]
    payloads = []
    for name, group in by_project.items():
        merged = _merge(group)
        if not merged:
            continue
        payload = {
            "session_id": session_id[:100] or "unknown",
            "occurred_at": _iso(max(float(c.get("at") or time.time()) for c in group)),
            "project": name[:200],
            "changes": merged,
            "agent_message": message,
            "client_redactions": sum(int(c.get("redactions") or 0) for c in group)
            + message_redactions,
        }
        dropped = fit(payload)
        if dropped:
            log(f"seal: dropped {len(dropped)} large change(s) to fit 256 KB: {', '.join(dropped)}")
        if payload["changes"]:
            payloads.append(payload)
    return payloads


def with_snapshot(changes: list[dict[str, Any]], result: snapshot.Result) -> list[dict[str, Any]]:
    """The turn's changes when a snapshot diff exists: it replaces the Edit/Write changes
    collected since the snapshot (one diff per file instead of one per call, and Bash-made
    changes too). Edit/Write changes from before it (a background subagent between turns) stay.
    Each file is labelled with the last Edit/Write/MultiEdit tool that touched it this turn,
    or "Bash" if none did."""
    tools: dict[str, str] = {}
    kept: list[dict[str, Any]] = []
    for change in changes:
        if float(change.get("at") or 0) >= result.started:
            tools[str(change.get("path") or "")] = str(change.get("tool") or "")
        else:
            kept.append(change)
    for change in result.changes:
        change["tool"] = tools.get(str(change.get("path") or "")) or "Bash"
    return kept + result.changes


def seal(
    session_id: str,
    agent_message: str,
    creds: Credentials,
    result: snapshot.Result | None = None,
) -> int:
    """Move this session's collected changes into the outbox. Returns how many turns were queued."""
    changes = take(collect.session_file(session_id))
    if result is not None:
        changes = with_snapshot(changes, result)
    if not changes:
        return 0
    queued = 0
    for payload in build_payloads(session_id, changes, agent_message):
        outbox.put(payload, creds.server, creds.token_id)
        queued += 1
    log(f"seal: {len(changes)} change(s) → {queued} turn(s) queued")
    return queued


def seal_stale(creds: Credentials, now: float | None = None) -> int:
    """Turns whose Stop hook never ran (interrupted, Claude Code closed): seal them without an
    agent message once they are an hour old."""
    now = time.time() if now is None else now
    snapshot.prune(now)
    queued = 0
    try:
        files = list((store.home() / "sessions").glob("*.jsonl"))
    except OSError:
        return 0
    for path in files:
        try:
            if now - path.stat().st_mtime < STALE_SESSION_SECONDS:
                continue
        except OSError:
            continue
        queued += seal(path.stem, "", creds)
    return queued


def discard(session_id: str) -> None:
    take(collect.session_file(session_id))
    snapshot.discard(session_id)


def clear_sessions() -> None:
    with contextlib.suppress(OSError):
        for path in (store.home() / "sessions").iterdir():
            store.remove(path)
    shutil.rmtree(store.home() / "turns", ignore_errors=True)
