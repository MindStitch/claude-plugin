"""Turn one Edit / Write / MultiEdit call into hunks: the changed lines plus up to 10 lines of
context, in the format ``POST /api/v1/ingest`` expects. Never the whole file.

Claude Code's PostToolUse input carries ``tool_response.originalFile`` (the file before the call;
``null`` for a new file) and ``structuredPatch`` for Edit and Write. We diff the original against
the file as it is now. If ``originalFile`` is missing we fall back to ``structuredPatch`` (3 lines
of context), then to rebuilding the original from ``old_string``/``new_string``.

A hunk is ``{"old_start", "new_start", "lines"}``; each line starts with ``+``, ``-`` or a space
and has no line break. Starts follow unified diff rules: 1-based, and for an empty side the line
before (so a new file is ``old_start`` 0).
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator
from typing import Any

CONTEXT = 10
MAX_LINE_CHARS = 2000  # the server rejects longer lines
MAX_HUNKS = 100  # per file, the server's limit
MAX_LINES_PER_CHANGE = 1000  # all hunks of one file in one tool call, context included
# Above this many line pairs, difflib's exact diff can get slow; let it use its heuristics.
_EXACT_DIFF_LIMIT = 4_000_000

Hunk = dict[str, Any]
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def split_lines(text: str) -> list[str]:
    """Lines without their line breaks (``\\n``, ``\\r\\n`` or ``\\r`` only, unlike
    ``str.splitlines``, so line numbers match editors). A final line break adds no line."""
    if not text:
        return []
    lines = _LINE_BREAK.split(text)
    if lines[-1] == "":
        lines.pop()
    return lines


def _grouped_opcodes(
    a: list[str], b: list[str], n: int
) -> Iterator[list[tuple[str, int, int, int, int]]]:
    """``SequenceMatcher.get_grouped_opcodes`` with the common head and tail trimmed first:
    edits are usually small, and this keeps big files fast."""
    head = 0
    limit = min(len(a), len(b))
    while head < limit and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < limit - head and a[len(a) - 1 - tail] == b[len(b) - 1 - tail]:
        tail += 1
    mid_a, mid_b = a[head : len(a) - tail], b[head : len(b) - tail]
    exact = len(mid_a) * len(mid_b) <= _EXACT_DIFF_LIMIT
    matcher = difflib.SequenceMatcher(None, mid_a, mid_b, autojunk=not exact)
    codes: list[tuple[str, int, int, int, int]] = []
    if head:
        codes.append(("equal", 0, head, 0, head))
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal" and i1 == i2:
            continue
        code = (str(op), i1 + head, i2 + head, j1 + head, j2 + head)
        if codes and codes[-1][0] == "equal" and op == "equal":
            prev = codes.pop()
            code = ("equal", prev[1], code[2], prev[3], code[4])
        codes.append(code)
    if tail:
        end = ("equal", len(a) - tail, len(a), len(b) - tail, len(b))
        if codes and codes[-1][0] == "equal":
            prev = codes.pop()
            end = ("equal", prev[1], end[2], prev[3], end[4])
        codes.append(end)
    if not any(code[0] != "equal" for code in codes):
        return
    # From here on, the same grouping as difflib.SequenceMatcher.get_grouped_opcodes.
    if codes[0][0] == "equal":
        tag, i1, i2, j1, j2 = codes[0]
        codes[0] = (tag, max(i1, i2 - n), i2, max(j1, j2 - n), j2)
    if codes[-1][0] == "equal":
        tag, i1, i2, j1, j2 = codes[-1]
        codes[-1] = (tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n))
    group: list[tuple[str, int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in codes:
        if tag == "equal" and i2 - i1 > 2 * n:
            group.append((tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)))
            yield group
            group = []
            i1, j1 = max(i1, i2 - n), max(j1, j2 - n)
        group.append((tag, i1, i2, j1, j2))
    if group and not (len(group) == 1 and group[0][0] == "equal"):
        yield group


def _start(first: int, length: int) -> int:
    return first + 1 if length else first


def diff_hunks(old: str | None, new: str, context: int = CONTEXT) -> list[Hunk]:
    """Hunks between two versions of a file; ``old=None`` means a new file."""
    a = split_lines(old or "")
    b = split_lines(new)
    hunks: list[Hunk] = []
    for group in _grouped_opcodes(a, b, context):
        lines: list[str] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines += [" " + line for line in a[i1:i2]]
                continue
            if tag in {"replace", "delete"}:
                lines += ["-" + line for line in a[i1:i2]]
            if tag in {"replace", "insert"}:
                lines += ["+" + line for line in b[j1:j2]]
        first, last = group[0], group[-1]
        hunks.append(
            {
                "old_start": _start(first[1], last[2] - first[1]),
                "new_start": _start(first[3], last[4] - first[3]),
                "lines": lines,
            }
        )
    return hunks


def from_structured_patch(patch: Any) -> list[Hunk]:
    """Claude Code's ``structuredPatch`` (3 lines of context) as our hunks."""
    hunks: list[Hunk] = []
    if not isinstance(patch, list):
        return hunks
    for item in patch:
        if not isinstance(item, dict):
            continue
        lines = [
            line
            for line in item.get("lines") or []
            if isinstance(line, str) and line[:1] in {"+", "-", " "}
        ]
        if not lines:
            continue
        hunks.append(
            {
                "old_start": max(0, int(item.get("oldStart") or 0)),
                "new_start": max(0, int(item.get("newStart") or 0)),
                "lines": [_LINE_BREAK.sub(" ", line) for line in lines],
            }
        )
    return hunks


def _undo_edit(text: str, old_string: str, new_string: str, replace_all: bool) -> str | None:
    if not new_string or new_string not in text:
        return None
    return text.replace(new_string, old_string, -1 if replace_all else 1)


def original_from_input(tool: str, tool_input: dict[str, Any], current: str) -> str | None:
    """Rebuild the file before an Edit/MultiEdit from the current text. None if we can't."""
    if tool == "Edit":
        return _undo_edit(
            current,
            str(tool_input.get("old_string") or ""),
            str(tool_input.get("new_string") or ""),
            bool(tool_input.get("replace_all")),
        )
    if tool == "MultiEdit":
        edits = tool_input.get("edits")
        if not isinstance(edits, list):
            return None
        text: str | None = current
        for edit in reversed(edits):
            if not isinstance(edit, dict) or text is None:
                return None
            text = _undo_edit(
                text,
                str(edit.get("old_string") or ""),
                str(edit.get("new_string") or ""),
                bool(edit.get("replace_all")),
            )
        return text
    return None


def apply_edits(tool: str, tool_input: dict[str, Any], original: str) -> str | None:
    """The file after an Edit/MultiEdit, from the original (when the file can't be read)."""
    edits: list[Any]
    if tool == "Edit":
        edits = [tool_input]
    elif tool == "MultiEdit" and isinstance(tool_input.get("edits"), list):
        edits = tool_input["edits"]
    else:
        return None
    text = original
    for edit in edits:
        if not isinstance(edit, dict):
            return None
        old = str(edit.get("old_string") or "")
        if not old or old not in text:
            return None
        text = text.replace(
            old, str(edit.get("new_string") or ""), -1 if edit.get("replace_all") else 1
        )
    return text


def tool_hunks(
    tool: str, tool_input: dict[str, Any], tool_response: Any, current: str | None
) -> list[Hunk] | None:
    """Hunks for one tool call. ``current`` is the file now (None if unreadable).
    Returns None when the change can't be worked out (then nothing is sent for it)."""
    response = tool_response if isinstance(tool_response, dict) else {}
    original = response.get("originalFile")
    is_new = tool == "Write" and (
        response.get("type") == "create" or ("originalFile" in response and original is None)
    )
    if current is None:
        if tool == "Write" and isinstance(tool_input.get("content"), str):
            current = str(tool_input["content"])
        elif isinstance(original, str):
            current = apply_edits(tool, tool_input, original)
        if current is None:
            return None
    if is_new:
        return diff_hunks(None, current)
    if isinstance(original, str):
        return diff_hunks(original, current)
    patch = from_structured_patch(response.get("structuredPatch"))
    if patch:
        return patch
    rebuilt = original_from_input(tool, tool_input, current)
    if rebuilt is not None:
        return diff_hunks(rebuilt, current)
    return None


def cap(hunks: list[Hunk]) -> list[Hunk]:
    """Server limits: at most 100 hunks, lines up to 2000 characters; and our own limit of
    ``MAX_LINES_PER_CHANGE`` lines per file and call. Run after redaction, so a secret is never
    cut in half before it is recognised."""
    out: list[Hunk] = []
    budget = MAX_LINES_PER_CHANGE
    for hunk in hunks[:MAX_HUNKS]:
        if budget <= 0:
            break
        lines = [line[:MAX_LINE_CHARS] for line in hunk["lines"][:budget]]
        budget -= len(lines)
        out.append({**hunk, "lines": lines})
    return out
