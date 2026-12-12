"""PostToolUse: turn one Edit / Write / MultiEdit call into a redacted change and append it to
this session's local file. No network.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from mindstitch import hunks, ignore, project, store
from mindstitch.log import log
from mindstitch.redaction import redact, redact_lines

TOOLS = {"Edit", "Write", "MultiEdit"}


def session_file(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")[:100]
    return store.home() / "sessions" / f"{safe}.jsonl"


def _read(path: Path) -> tuple[bytes | None, str | None]:
    try:
        return path.read_bytes(), None
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"unreadable ({exc.__class__.__name__})"


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").removeprefix("﻿")


def build_change(hook_input: dict[str, Any], root: Path) -> dict[str, Any] | None:
    """The change to queue for this tool call, or None to skip it (logged)."""
    tool = str(hook_input.get("tool_name") or "")
    tool_input = hook_input.get("tool_input")
    if tool not in TOOLS or not isinstance(tool_input, dict):
        return None
    file_path = str(tool_input.get("file_path") or "")
    if not file_path:
        return None
    rel = project.relative_path(root, file_path)
    if rel is None:
        log(f"collect: skipped a file outside the project ({tool})")
        return None
    reason = ignore.ProjectIgnores(root).reason(rel)
    if reason:
        log(f"collect: skipped {rel} ({reason})")
        return None

    data, problem = _read(root / rel)
    response = hook_input.get("tool_response")
    original = response.get("originalFile") if isinstance(response, dict) else None
    for blob in (data, original.encode("utf-8") if isinstance(original, str) else None):
        if blob is not None and (problem := ignore.content_problem(blob)):
            break
    if problem:
        log(f"collect: skipped {rel} ({problem})")
        return None

    found = hunks.tool_hunks(tool, tool_input, response, None if data is None else _decode(data))
    if not found:
        log(f"collect: no diff for {rel} ({tool})")
        return None

    redactions = 0
    redacted_hunks = []
    for hunk in found:
        lines, n = redact_lines(hunk["lines"])
        redactions += n
        redacted_hunks.append({**hunk, "lines": lines})
    rel, n = redact(rel)
    redactions += n
    return {
        "at": time.time(),
        "root": str(root),
        "project": root.name,
        "path": rel,
        "tool": tool,
        "language": project.language(rel),
        "hunks": hunks.cap(redacted_hunks),
        "redactions": redactions,
    }


def append(session_id: str, change: dict[str, Any]) -> None:
    path = session_file(session_id)
    store.ensure_dir(path.parent)
    line = json.dumps(change, ensure_ascii=False) + "\n"
    for attempt in range(10):
        try:
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
            return
        except PermissionError:  # Windows: the Stop hook is renaming the file right now
            if attempt == 9:
                raise
            time.sleep(0.02)
