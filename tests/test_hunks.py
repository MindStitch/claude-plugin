"""Hunk extraction: changed lines + up to 10 lines of context, never whole files."""

import difflib
import random
import re
from typing import Any

import pytest

from mindstitch import hunks
from mindstitch.hunks import cap, diff_hunks, split_lines, tool_hunks

LINE = re.compile(r"^[+\- ][^\r\n]*$")  # the server's pattern for a hunk line


def numbered(n: int) -> str:
    return "".join(f"line {i}\n" for i in range(1, n + 1))


def assert_valid(found: list[dict[str, Any]]) -> None:
    for hunk in found:
        assert set(hunk) == {"old_start", "new_start", "lines"}
        assert hunk["old_start"] >= 0 and hunk["new_start"] >= 0
        assert all(LINE.match(line) for line in hunk["lines"])


def test_split_lines() -> None:
    assert split_lines("") == []
    assert split_lines("a\nb\n") == ["a", "b"]
    assert split_lines("a\r\nb") == ["a", "b"]
    assert split_lines("a\rb\n\n") == ["a", "b", ""]
    assert split_lines("form\x0cfeed\u2028x") == ["form\x0cfeed\u2028x"]  # not line breaks


def test_edit_in_the_middle_sends_ten_lines_of_context() -> None:
    old = numbered(100)
    new = old.replace("line 50\n", "line fifty\n")
    [hunk] = diff_hunks(old, new)
    assert hunk["old_start"] == 40 and hunk["new_start"] == 40
    assert hunk["lines"][:10] == [f" line {i}" for i in range(40, 50)]
    assert hunk["lines"][10:12] == ["-line 50", "+line fifty"]
    assert hunk["lines"][12:] == [f" line {i}" for i in range(51, 61)]


def test_far_apart_edits_are_separate_hunks_and_close_ones_merge() -> None:
    old = numbered(200)
    far = old.replace("line 20\n", "X\n").replace("line 150\n", "Y\n")
    assert len(diff_hunks(old, far)) == 2
    close = old.replace("line 20\n", "X\n").replace("line 35\n", "Y\n")
    assert len(diff_hunks(old, close)) == 1


def test_new_file_is_all_added_lines_from_zero() -> None:
    [hunk] = diff_hunks(None, "a\nb\n")
    assert hunk == {"old_start": 0, "new_start": 1, "lines": ["+a", "+b"]}


def test_identical_text_has_no_hunks() -> None:
    assert diff_hunks("a\nb\n", "a\nb\n") == []


def apply(old: list[str], found: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Rebuild (old, new) from the hunks and the unchanged lines between them."""
    rebuilt_old: list[str] = []
    rebuilt_new: list[str] = []
    pos = 0  # next old line (0-based) not yet copied
    for hunk in found:
        start = (
            hunk["old_start"] - 1 if any(x[0] in " -" for x in hunk["lines"]) else hunk["old_start"]
        )
        rebuilt_old += old[pos:start]
        rebuilt_new += old[pos:start]
        assert len(rebuilt_new) == hunk["new_start"] - (
            1 if any(x[0] in " +" for x in hunk["lines"]) else 0
        )
        for line in hunk["lines"]:
            if line[0] in " -":
                rebuilt_old.append(line[1:])
            if line[0] in " +":
                rebuilt_new.append(line[1:])
        pos = start + sum(1 for x in hunk["lines"] if x[0] in " -")
    return rebuilt_old + old[pos:], rebuilt_new + old[pos:]


def edge_context(hunk: dict[str, Any]) -> tuple[int, int]:
    lines = hunk["lines"]
    head = next(i for i, x in enumerate(lines) if x[0] != " ")
    tail = next(i for i, x in enumerate(reversed(lines)) if x[0] != " ")
    return head, tail


@pytest.mark.parametrize("seed", range(60))
def test_hunks_are_a_correct_diff_with_ten_lines_of_context(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 (test data, not crypto)
    old = [f"l{rng.randint(0, 30)}" for _ in range(rng.randint(0, 80))]
    new = list(old)
    for _ in range(rng.randint(1, 6)):
        pos = rng.randint(0, len(new))
        action = rng.choice(["insert", "delete", "replace"])
        if action == "insert" or not new:
            new.insert(pos, f"new{rng.randint(0, 99)}")
        elif action == "delete":
            del new[min(pos, len(new) - 1)]
        else:
            new[min(pos, len(new) - 1)] = f"changed{rng.randint(0, 99)}"
    found = diff_hunks("".join(x + "\n" for x in old), "".join(x + "\n" for x in new))
    assert_valid(found)
    if old == new:
        assert found == []
        return
    assert apply(old, found) == (old, new)
    reference = list(difflib.unified_diff(old, new, n=10, lineterm=""))
    assert len(found) <= sum(1 for line in reference if line.startswith("@@"))
    for hunk in found:
        head, tail = edge_context(hunk)
        assert head <= 10 and tail <= 10


# Payload shapes captured from Claude Code 2.1.304 (PostToolUse tool_response).
ORIGINAL = "line1\nline2\nfoo = 1\nline4\n"


def test_edit_uses_original_file() -> None:
    found = tool_hunks(
        "Edit",
        {"file_path": "a.py", "old_string": "foo = 1", "new_string": "foo = 2"},
        {"originalFile": ORIGINAL, "structuredPatch": [], "oldString": "foo = 1"},
        ORIGINAL.replace("foo = 1", "foo = 2"),
    )
    assert found == [
        {
            "old_start": 1,
            "new_start": 1,
            "lines": [" line1", " line2", "-foo = 1", "+foo = 2", " line4"],
        }
    ]


def test_write_on_existing_file_sends_only_the_changed_region() -> None:
    old = numbered(300)
    new = old.replace("line 150\n", "line 150 changed\n")
    found = tool_hunks(
        "Write",
        {"file_path": "big.py", "content": new},
        {"type": "update", "originalFile": old, "structuredPatch": []},
        new,
    )
    assert found is not None
    sent = [line for hunk in found for line in hunk["lines"]]
    assert len(sent) == 22  # 1 removed + 1 added + 2 x 10 context, not 300
    assert "+line 150 changed" in sent


def test_write_new_file() -> None:
    found = tool_hunks(
        "Write",
        {"file_path": "new.py", "content": "print(1)"},
        {"type": "create", "originalFile": None, "structuredPatch": []},
        "print(1)",
    )
    assert found == [{"old_start": 0, "new_start": 1, "lines": ["+print(1)"]}]


def test_fallback_to_structured_patch_without_original_file() -> None:
    patch = [
        {
            "oldStart": 3,
            "oldLines": 1,
            "newStart": 3,
            "newLines": 1,
            "lines": ["-a", "+b", "\\ No newline at end of file"],
        }
    ]
    found = tool_hunks("Write", {"content": "x"}, {"type": "update", "structuredPatch": patch}, "x")
    assert found == [{"old_start": 3, "new_start": 3, "lines": ["-a", "+b"]}]


def test_fallback_rebuilds_edit_from_old_and_new_string() -> None:
    current = numbered(30).replace("line 15\n", "NEW\n")
    found = tool_hunks("Edit", {"old_string": "line 15", "new_string": "NEW"}, {}, current)
    assert found is not None
    assert "-line 15" in found[0]["lines"] and "+NEW" in found[0]["lines"]


def test_fallback_replace_all_and_multiedit() -> None:
    current = "b\nx\nb\n"
    found = tool_hunks(
        "Edit", {"old_string": "a", "new_string": "b", "replace_all": True}, {}, current
    )
    assert found is not None
    assert found[0]["lines"] == ["-a", "+b", " x", "-a", "+b"]
    multi = tool_hunks(
        "MultiEdit",
        {
            "edits": [
                {"old_string": "one", "new_string": "1"},
                {"old_string": "two", "new_string": "2"},
            ]
        },
        {},
        "1\n2\n",
    )
    assert multi == [{"old_start": 1, "new_start": 1, "lines": ["-one", "-two", "+1", "+2"]}]


def test_unreadable_file_uses_tool_input_or_original() -> None:
    write = tool_hunks("Write", {"content": "a\n"}, {"type": "create"}, None)
    assert write == [{"old_start": 0, "new_start": 1, "lines": ["+a"]}]
    edit = tool_hunks(
        "Edit", {"old_string": "foo = 1", "new_string": "foo = 2"}, {"originalFile": ORIGINAL}, None
    )
    assert edit is not None and "+foo = 2" in edit[0]["lines"]


def test_unknown_change_returns_none() -> None:
    assert tool_hunks("Write", {"content": "x"}, {"type": "update"}, "x") is None
    assert tool_hunks("Edit", {"old_string": "a", "new_string": "zzz"}, {}, "nothing here") is None


def test_cap_limits() -> None:
    long_line = "+" + "x" * 5000
    capped = cap([{"old_start": 0, "new_start": 1, "lines": [long_line]}])
    assert len(capped[0]["lines"][0]) == hunks.MAX_LINE_CHARS
    many = [{"old_start": i, "new_start": i, "lines": ["+a"]} for i in range(150)]
    assert len(cap(many)) == hunks.MAX_HUNKS
    huge = [{"old_start": 0, "new_start": 1, "lines": ["+a"] * 5000}]
    assert sum(len(h["lines"]) for h in cap(huge)) == hunks.MAX_LINES_PER_CHANGE


def test_crlf_files_have_no_carriage_returns_in_lines() -> None:
    old = "a\r\nb\r\nc\r\n"
    found = diff_hunks(old, old.replace("b", "B"))
    assert_valid(found)
    assert found[0]["lines"] == [" a", "-b", "+B", " c"]


def test_large_file_diff_is_fast() -> None:
    import time

    old = "".join(f"value_{i % 7} = {i}\n" for i in range(5000))
    new = old.replace(f"value_{2500 % 7} = 2500\n", "value_x = 'changed'\n")
    start = time.perf_counter()
    found = diff_hunks(old, new)
    assert time.perf_counter() - start < 0.5
    assert len(found) == 1
