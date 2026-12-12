"""PostToolUse collection, sealing a turn, the offline queue and idempotency keys."""

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from mindstitch import collect, hooks, outbox, pause, store, turns
from mindstitch.credentials import Credentials

FAKE_KEY = "sk-ant-api03-" + "a1B2c3D4e5F6g7H8i9J0" * 2
IDEMPOTENCY = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")  # the server's header pattern


def edit_event(
    project: Path, rel: str, before: str | None, after: str, session: str = "s1"
) -> dict[str, Any]:
    path = project / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(after, encoding="utf-8", newline="")
    return {
        "session_id": session,
        "cwd": str(project),
        "hook_event_name": "PostToolUse",
        "tool_name": "Write" if before is None else "Edit",
        "tool_input": {"file_path": str(path), "old_string": "", "new_string": ""},
        "tool_response": {"originalFile": before, "type": "create" if before is None else "update"},
    }


def collected(session: str = "s1") -> list[dict[str, Any]]:
    path = collect.session_file(session)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_edit_is_collected_relative_and_redacted(project: Path, creds: Credentials) -> None:
    before = "import os\n\nkey = load()\n"
    after = f'import os\n\nkey = "{FAKE_KEY}"\n'
    hooks.post_tool_use(edit_event(project, "src/app ü.py", before, after))
    [change] = collected()
    assert change["path"] == "src/app ü.py"
    assert change["project"] == "my projét"
    assert change["language"] == "python"
    assert change["redactions"] == 1
    text = json.dumps(change, ensure_ascii=False)
    assert FAKE_KEY not in text
    assert "[REDACTED:ANTHROPIC_KEY]" in text


def test_windows_style_and_relative_paths(project: Path, creds: Credentials) -> None:
    event = edit_event(project, "pkg/mod.py", "a\n", "b\n")
    event["tool_input"]["file_path"] = "pkg\\mod.py" if "\\" in str(project) else "pkg/mod.py"
    hooks.post_tool_use(event)
    assert collected()[0]["path"] == "pkg/mod.py"


def test_skips_files_outside_ignored_binary_and_large(
    project: Path, tmp_path: Path, creds: Credentials
) -> None:
    outside = tmp_path / "elsewhere.py"
    outside.write_text("x\n", encoding="utf-8")
    event = edit_event(project, "ok.py", "a\n", "b\n")
    event["tool_input"]["file_path"] = str(outside)
    hooks.post_tool_use(event)
    (project / ".gitignore").write_text("dist/\n", encoding="utf-8")
    hooks.post_tool_use(edit_event(project, "dist/bundle.js", "a\n", "b\n"))
    hooks.post_tool_use(edit_event(project, ".env", "A=1\n", "A=2\n"))
    hooks.post_tool_use(edit_event(project, "big.py", "a\n", "x = 1\n" * 40000))
    (project / "data.py").write_bytes(b"a\x00b\n")
    hooks.post_tool_use(
        {
            **edit_event(project, "ok.py", "a\n", "b\n"),
            "tool_input": {"file_path": str(project / "data.py")},
        }
    )
    assert collected() == []


def test_nothing_is_collected_when_signed_out_paused_or_disabled(
    project: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause.pause_session("s1")
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n"))
    pause.resume_session("s1")
    pause.pause_project(project)
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n"))
    pause.resume_project(project)
    monkeypatch.setenv("MINDSTITCH_DISABLED", "1")
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n"))
    monkeypatch.delenv("MINDSTITCH_DISABLED")
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "c\n"))
    assert len(collected()) == 1


def test_utf8_and_latin1_files(project: Path, creds: Credentials) -> None:
    hooks.post_tool_use(edit_event(project, "i18n.py", "x = 'a'\n", "x = '日本語 café 🙂'\n"))
    path = project / "legacy.py"
    path.write_bytes("y = 'caf\xe9'\n".encode("latin-1"))
    event = edit_event(project, "legacy.py", "y = 1\n", "")
    path.write_bytes("y = 'caf\xe9'\n".encode("latin-1"))
    hooks.post_tool_use(event)
    changes = collected()
    assert "+x = '日本語 café 🙂'" in changes[0]["hunks"][0]["lines"]
    assert any("caf�" in line for line in changes[1]["hunks"][0]["lines"])


def test_stop_seals_a_turn_with_message_and_redaction_count(
    project: Path, creds: Credentials, spawned: list[tuple[str, ...]]
) -> None:
    store.write_json(store.home() / "config.json", {"send_agent_message": True})
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", f"k = '{FAKE_KEY}'\n"))
    hooks.post_tool_use(edit_event(project, "a.py", f"k = '{FAKE_KEY}'\n", "k = None\n"))
    hooks.post_tool_use(edit_event(project, "b.py", None, "print(1)\n"))
    hooks.stop(
        {"session_id": "s1", "cwd": str(project), "last_assistant_message": f"Set {FAKE_KEY}"}
    )
    [item] = outbox.items()
    payload = item.payload
    assert payload["session_id"] == "s1"
    assert payload["project"] == "my projét"
    assert [c["path"] for c in payload["changes"]] == ["a.py", "b.py"]
    assert len(payload["changes"][0]["hunks"]) == 2  # both edits of a.py
    assert payload["agent_message"] == "Set [REDACTED:ANTHROPIC_KEY]"
    assert payload["client_redactions"] == 3
    assert payload["occurred_at"].endswith("+00:00")
    assert item.server == creds.server and item.token_id == creds.token_id
    assert spawned == [("sender",)]
    assert collected() == []
    assert FAKE_KEY not in item.path.read_text(encoding="utf-8")


def test_agent_message_is_off_by_default_and_can_be_turned_on(
    project: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    def turn(before: str, after: str) -> str:
        hooks.post_tool_use(edit_event(project, "a.py", before, after))
        hooks.stop({"session_id": "s1", "cwd": str(project), "last_assistant_message": "hello"})
        return str(outbox.items()[-1].payload["agent_message"])

    assert turn("a\n", "b\n") == ""  # default: not sent
    store.write_json(store.home() / "config.json", {"send_agent_message": True})
    assert turn("b\n", "c\n") == "hello"
    monkeypatch.setenv("MINDSTITCH_SEND_AGENT_MESSAGE", "0")  # env wins over the file
    assert turn("c\n", "d\n") == ""
    store.write_json(store.home() / "config.json", {"send_agent_message": False})
    monkeypatch.setenv("MINDSTITCH_SEND_AGENT_MESSAGE", "yes")
    assert turn("d\n", "e\n") == "hello"


def test_agent_message_is_cut_to_4000_after_redaction() -> None:
    [payload] = turns.build_payloads(
        "s", [{"path": "a.py", "project": "p", "hunks": [], "at": 1.0}], "x" * 5000
    )
    assert len(payload["agent_message"]) == 4000


def test_stop_without_changes_or_sign_in_queues_nothing(
    project: Path, spawned: list[tuple[str, ...]]
) -> None:
    hooks.stop({"session_id": "s1", "cwd": str(project), "last_assistant_message": "hi"})
    assert outbox.count() == 0
    assert spawned == []


def test_paused_turn_is_discarded(project: Path, creds: Credentials) -> None:
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n"))
    pause.pause_session("s1")
    hooks.stop({"session_id": "s1", "cwd": str(project)})
    assert outbox.count() == 0 and collected() == []


def test_each_turn_gets_its_own_uuid_idempotency_key(project: Path, creds: Credentials) -> None:
    for i in range(3):
        hooks.post_tool_use(edit_event(project, "a.py", f"{i}\n", f"{i + 1}\n"))
        hooks.stop({"session_id": "s1", "cwd": str(project)})
    keys = [item.key for item in outbox.items()]
    assert len(set(keys)) == 3
    for key in keys:
        assert IDEMPOTENCY.match(key)
        assert str(uuid.UUID(key)) == key


def test_turns_sealed_in_the_same_millisecond_stay_in_order(creds: Credentials) -> None:
    keys = [outbox.put({"changes": []}, creds.server, creds.token_id).key for _ in range(20)]
    assert [item.key for item in outbox.items()] == keys


def test_queued_turn_keeps_its_key_when_reloaded(creds: Credentials) -> None:
    item = outbox.put({"session_id": "s", "changes": [{"path": "a"}]}, creds.server, creds.token_id)
    [again] = outbox.items()
    assert again.key == item.key
    assert again.payload == item.payload


def test_outbox_limits_500_turns_and_7_days(
    creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    old = outbox.put({"changes": []}, creds.server, creds.token_id, now=now - 8 * 24 * 3600)
    with monkeypatch.context() as m:  # fill the queue quickly, then prune once
        m.setattr(outbox, "prune", lambda now=None: 0)
        for i in range(504):
            outbox.put({"changes": [], "i": i}, creds.server, creds.token_id, now=now + i / 1000)
    outbox.put({"changes": [], "i": 504}, creds.server, creds.token_id, now=now + 1)
    items = outbox.items()
    assert len(items) == outbox.MAX_ITEMS
    assert old.path.exists() is False
    assert items[0].payload["i"] == 5  # the oldest beyond 500 went first
    assert items[-1].payload["i"] == 504


def test_fit_drops_largest_changes_first() -> None:
    payload = {
        "changes": [
            {"path": "small.py", "hunks": [{"lines": ["+a"]}]},
            {"path": "huge.py", "hunks": [{"lines": ["+" + "x" * 2000] * 200}]},
        ]
    }
    assert turns.fit(payload, limit=10_000) == ["huge.py"]
    assert [c["path"] for c in payload["changes"]] == ["small.py"]


def test_two_projects_in_one_turn_make_two_turns(
    project: Path, tmp_path: Path, creds: Credentials
) -> None:
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n"))
    change = collect.build_change(edit_event(other, "z.py", "a\n", "b\n"), other)
    assert change is not None
    collect.append("s1", change)
    hooks.stop({"session_id": "s1", "cwd": str(project)})
    assert sorted(i.payload["project"] for i in outbox.items()) == ["my projét", "other"]


def test_stale_sessions_are_sealed_without_message(project: Path, creds: Credentials) -> None:
    hooks.post_tool_use(edit_event(project, "a.py", "a\n", "b\n", session="old"))
    assert turns.seal_stale(creds, now=time.time() + 30) == 0
    assert turns.seal_stale(creds, now=time.time() + 2 * 3600) == 1
    assert outbox.items()[0].payload["agent_message"] == ""
