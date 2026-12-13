"""Whole-turn capture in a real git repository: snapshot at UserPromptSubmit, one diff per file
at Stop, whatever changed the file. Also: the user's repository is never written, nothing
unredacted is stored, and everything falls back to Edit/Write capture when it must."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from conftest import LINES, git, write
from mindstitch import hooks, main, outbox, pause, snapshot, store
from mindstitch.credentials import Credentials

FAKE_KEY = "sk-ant-api03-" + "a1B2c3D4e5F6g7H8i9J0" * 2
SESSION = "s1"


@pytest.fixture(autouse=True)
def roomy_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """What is captured mustn't depend on this machine's speed: lift the time budgets here
    (test_launcher checks the real hooks against the one-second limit)."""
    for name in ("BEGIN_UNTIL", "FINISH_UNTIL", "BEGIN_BUDGET", "FINISH_BUDGET"):
        monkeypatch.setattr(snapshot, name, 60.0)


def prompt(root: Path, session: str = SESSION, prompt_id: str = "p1") -> bytes:
    """The UserPromptSubmit hook, through the same entry point Claude Code uses."""
    event = {"session_id": session, "prompt_id": prompt_id, "cwd": str(root), "prompt": "go"}
    return main.run_hook("user-prompt-submit", json.dumps(event).encode())


def stop(root: Path, session: str = SESSION) -> dict[str, Any] | None:
    hooks.stop({"session_id": session, "cwd": str(root), "last_assistant_message": "done"})
    items = outbox.items()
    return items[-1].payload if items else None


def by_path(payload: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    assert payload is not None
    return {change["path"]: change for change in payload["changes"]}


def edit_event(root: Path, rel: str, tool: str, before: str | None) -> dict[str, Any]:
    return {
        "session_id": SESSION,
        "cwd": str(root),
        "tool_name": tool,
        "tool_input": {"file_path": str(root / rel), "old_string": "", "new_string": ""},
        "tool_response": {"originalFile": before, "type": "create" if before is None else "update"},
    }


def tree_state(root: Path) -> dict[str, str]:
    """Every file under .git (except the object store's pack/loose layout, compared by name)
    with its content hash and modification time: anything written shows up here."""
    state = {}
    for path in sorted((root / ".git").rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            state[path.relative_to(root).as_posix()] = (
                f"{hashlib.sha256(data).hexdigest()}:{path.stat().st_mtime_ns}"
            )
    return state


# --- what is captured --------------------------------------------------------------------------


def test_a_bash_made_edit_is_one_diff_with_10_lines_of_context(
    repo: Path, creds: Credentials
) -> None:
    assert prompt(repo) == b""  # prints nothing: it would go into Claude's context
    # What a `python -c` or `sed -i` run by the agent does: rewrite the file, no Edit tool.
    write(repo, "src/calc.py", LINES.replace("line 20\n", "line twenty\n"))
    payload = stop(repo)
    [change] = by_path(payload).values()
    assert change["path"] == "src/calc.py"
    assert change["tool"] == "Bash"
    assert change["language"] == "python"
    [hunk] = change["hunks"]
    assert hunk["old_start"] == 10 and hunk["new_start"] == 10
    assert hunk["lines"][:10] == [f" line {i}" for i in range(10, 20)]
    assert hunk["lines"][10:12] == ["-line 20", "+line twenty"]
    assert hunk["lines"][12:] == [f" line {i}" for i in range(21, 31)]
    assert payload is not None and payload["project"] == "my repö"
    assert snapshot.load(SESSION) is None  # the snapshot is gone after Stop


def test_write_then_edit_of_the_same_file_is_one_diff(repo: Path, creds: Credentials) -> None:
    prompt(repo)
    write(repo, "src/new.py", "a = 1\n")
    hooks.post_tool_use(edit_event(repo, "src/new.py", "Write", None))
    write(repo, "src/new.py", "a = 2\nb = 3\n")
    hooks.post_tool_use(edit_event(repo, "src/new.py", "Edit", "a = 1\n"))
    changes = by_path(stop(repo))
    assert list(changes) == ["src/new.py"]
    change = changes["src/new.py"]
    assert change["tool"] == "Edit"  # the last tool that touched it
    assert change["hunks"] == [{"old_start": 0, "new_start": 1, "lines": ["+a = 2", "+b = 3"]}]


def test_new_and_deleted_files(repo: Path, creds: Credentials) -> None:
    prompt(repo)
    write(repo, "src/brand_new.py", "x = 1\n")
    (repo / "docs" / "old.md").unlink()
    changes = by_path(stop(repo))
    assert changes["src/brand_new.py"]["hunks"] == [
        {"old_start": 0, "new_start": 1, "lines": ["+x = 1"]}
    ]
    assert changes["docs/old.md"]["hunks"] == [
        {"old_start": 1, "new_start": 0, "lines": ["-# Old", "-", "-Going away."]}
    ]
    assert changes["docs/old.md"]["language"] == "markdown"


def test_uncommitted_files_are_diffed_against_their_state_at_the_prompt(
    repo: Path, creds: Credentials
) -> None:
    write(repo, "src/keep.py", "keep = 'mine'\n")  # the user's own uncommitted work
    write(repo, "notes.txt", "draft\n")  # untracked, untouched during the turn
    write(repo, "todo.txt", "one\n")  # untracked, changed during the turn
    prompt(repo)
    write(repo, "src/keep.py", "keep = 'mine'\nmore = 1\n")
    write(repo, "todo.txt", "one\ntwo\n")
    changes = by_path(stop(repo))
    assert set(changes) == {"src/keep.py", "todo.txt"}
    assert changes["src/keep.py"]["hunks"][0]["lines"] == [" keep = 'mine'", "+more = 1"]
    assert changes["todo.txt"]["hunks"][0]["lines"] == [" one", "+two"]


def test_a_file_the_agent_commits_is_still_captured(repo: Path, creds: Credentials) -> None:
    prompt(repo)
    write(repo, "src/keep.py", "keep = False\n")
    write(repo, "src/added.py", "added = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "agent commit")  # clean again against the new index
    changes = by_path(stop(repo))
    assert changes["src/keep.py"]["hunks"][0]["lines"] == ["-keep = True", "+keep = False"]
    assert changes["src/added.py"]["hunks"][0]["lines"] == ["+added = 1"]


def test_ignored_secret_binary_and_large_files_are_never_sent(
    repo: Path, creds: Credentials
) -> None:
    write(repo, ".mindstitchignore", "private/\n")
    git(repo, "add", ".mindstitchignore")
    git(repo, "commit", "-q", "-m", "ignore")
    prompt(repo)
    write(repo, "build/out.js", "generated()\n")  # .gitignore
    write(repo, "debug.log", "log\n")  # .gitignore
    write(repo, "private/plan.md", "secret plan\n")  # .mindstitchignore
    write(repo, ".env", f"KEY={FAKE_KEY}\n")  # built-in list
    write(repo, "package-lock.json", "{}\n")  # built-in list
    (repo / "data.py").write_bytes(b"x = 1\x00\x01\n")  # binary
    write(repo, "big.py", "x = 1\n" * 40_000)  # over 200 KB
    write(repo, "ok.py", "ok = 1\n")
    payload = stop(repo)
    assert list(by_path(payload)) == ["ok.py"]
    text = json.dumps(payload)
    assert "secret plan" not in text and FAKE_KEY not in text


def test_secrets_are_redacted_before_anything_is_stored(repo: Path, creds: Credentials) -> None:
    write(repo, "config.py", f'API_KEY = "{FAKE_KEY}"\n')  # untracked, with a secret
    prompt(repo)
    stored = [
        p.read_text(encoding="utf-8")
        for folder in ("turns", "snapshots")
        for p in (store.home() / folder).rglob("*.json")
    ]
    assert stored and all(FAKE_KEY not in text for text in stored)
    assert any("[REDACTED:" in text for text in stored)
    write(repo, "config.py", f'API_KEY = "{FAKE_KEY}"\nDEBUG = True\n')
    write(repo, "src/keep.py", f'token = "{FAKE_KEY}"\n')
    payload = stop(repo)
    assert payload is not None
    assert FAKE_KEY not in json.dumps(payload)
    changes = by_path(payload)
    assert changes["config.py"]["hunks"][0]["lines"][0].startswith(' API_KEY = "[REDACTED:')
    assert "[REDACTED:" in changes["src/keep.py"]["hunks"][0]["lines"][1]
    assert payload["client_redactions"] >= 2
    for folder in ("turns", "snapshots", "outbox"):
        for p in (store.home() / folder).rglob("*.json"):
            assert FAKE_KEY not in p.read_text(encoding="utf-8")


def test_crlf_files_with_autocrlf_show_only_the_changed_line(
    repo: Path, creds: Credentials
) -> None:
    git(repo, "config", "core.autocrlf", "true")
    (repo / "win.txt").write_bytes(b"a\r\nb\r\nc\r\n")
    git(repo, "add", "win.txt")
    git(repo, "commit", "-q", "-m", "crlf")  # the blob has LF, the work tree CRLF
    prompt(repo)
    (repo / "win.txt").write_bytes(b"a\r\nB\r\nc\r\n")
    [change] = by_path(stop(repo)).values()
    assert change["hunks"][0]["lines"] == [" a", "-b", "+B", " c"]


def test_an_interrupted_turn_is_sent_with_the_next_one(repo: Path, creds: Credentials) -> None:
    assert snapshot.begin(SESSION, "p1", repo) == "started"
    write(repo, "src/keep.py", "keep = 1\n")  # then Esc: no Stop
    assert snapshot.begin(SESSION, "p2", repo) == "kept"
    write(repo, "src/second.py", "second = 2\n")
    assert set(by_path(stop(repo))) == {"src/keep.py", "src/second.py"}


def test_edit_write_changes_from_before_the_snapshot_are_kept(
    repo: Path, creds: Credentials
) -> None:
    # A background subagent edited between two turns: collected, but before this snapshot.
    write(repo, "src/early.py", "early = 1\n")
    hooks.post_tool_use(edit_event(repo, "src/early.py", "Write", None))
    prompt(repo)
    write(repo, "src/calc.py", "changed\n")
    changes = by_path(stop(repo))
    assert changes["src/early.py"]["tool"] == "Write"
    assert changes["src/calc.py"]["tool"] == "Bash"


def test_the_users_repository_is_never_written(repo: Path, creds: Credentials) -> None:
    write(repo, "src/keep.py", "dirty\n")
    write(repo, "untracked.py", "u = 1\n")
    git(repo, "stash", "push", "-q", "--include-untracked")
    git(repo, "stash", "pop", "-q")
    git(repo, "status", "--porcelain")  # let git refresh its own index first
    before = tree_state(repo)
    prompt(repo)
    write(repo, "src/calc.py", "x\n")
    write(repo, "src/keep.py", "dirty again\n")
    (repo / "docs" / "old.md").unlink()
    assert stop(repo) is not None
    assert tree_state(repo) == before
    status = git(repo, "status", "--porcelain")
    assert " M src/calc.py" in status and "?? untracked.py" in status


# --- fallbacks ---------------------------------------------------------------------------------


def test_outside_git_only_edit_and_write_are_collected(project: Path, creds: Credentials) -> None:
    # ``project`` has a fake .git folder: git can't use it, like a folder that isn't a repo.
    prompt(project)
    assert snapshot.load(SESSION) is None
    write(project, "made_by_bash.py", "x = 1\n")
    write(project, "edited.py", "y = 2\n")
    hooks.post_tool_use(edit_event(project, "edited.py", "Edit", "y = 1\n"))
    changes = by_path(stop(project))
    assert list(changes) == ["edited.py"]
    assert changes["edited.py"]["tool"] == "Edit"


def test_no_git_dir_at_all(tmp_path: Path, creds: Credentials) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    assert snapshot.begin(SESSION, "p", folder) == "unavailable: not a git repository"


def test_running_out_of_time_falls_back_and_backs_off_after_two_git_timeouts(
    repo: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: object, **kwargs: object) -> bytes:
        raise snapshot.GitTimedOut("git status took longer than the time budget")

    with monkeypatch.context() as m:
        m.setattr(snapshot.Git, "collect", staticmethod(slow))
        assert snapshot.begin(SESSION, "p1", repo).startswith("unavailable: git status took")
        assert snapshot.unavailable_reason(repo) is None  # one hiccup: try again next prompt
        assert snapshot.begin(SESSION, "p2", repo).startswith("unavailable")
    reason = snapshot.unavailable_reason(repo)
    assert reason is not None and reason.startswith("skipped for a day")
    assert snapshot.begin(SESSION, "p3", repo) == f"unavailable: {reason}"
    # Edit/Write capture still works meanwhile.
    write(repo, "src/keep.py", "keep = 2\n")
    hooks.post_tool_use(edit_event(repo, "src/keep.py", "Edit", "keep = True\n"))
    assert list(by_path(stop(repo))) == ["src/keep.py"]


def test_a_slow_diff_at_stop_sends_the_edit_write_changes(
    repo: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt(repo)
    write(repo, "src/keep.py", "keep = 2\n")
    hooks.post_tool_use(edit_event(repo, "src/keep.py", "Edit", "keep = True\n"))
    write(repo, "by_bash.py", "b = 1\n")
    monkeypatch.setattr(snapshot, "FINISH_UNTIL", 0.0)
    assert list(by_path(stop(repo))) == ["src/keep.py"]
    assert snapshot.load(SESSION) is None


def test_too_many_uncommitted_files_falls_back(
    repo: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshot, "MAX_DIRTY_FILES", 3)
    for i in range(5):
        write(repo, f"gen/f{i}.py", f"x = {i}\n")
    assert snapshot.begin(SESSION, "p", repo) == "unavailable: more than 3 uncommitted files"


def test_paused_signed_out_and_disabled_take_no_snapshot(
    repo: Path, creds: Credentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause.pause_session(SESSION)
    prompt(repo)
    assert snapshot.load(SESSION) is None
    pause.resume_session(SESSION)
    monkeypatch.setenv("MINDSTITCH_DISABLED", "1")
    prompt(repo)
    assert snapshot.load(SESSION) is None
    monkeypatch.delenv("MINDSTITCH_DISABLED")
    prompt(repo)
    assert snapshot.load(SESSION) is not None
    pause.pause_project(repo)
    write(repo, "src/keep.py", "paused\n")
    assert stop(repo) is None  # nothing sealed, and the snapshot is dropped
    assert snapshot.load(SESSION) is None


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_a_symlink_to_outside_the_project_is_never_read(
    repo: Path, tmp_path: Path, creds: Credentials
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("private\n", encoding="utf-8")
    prompt(repo)
    (repo / "link.txt").symlink_to(outside)
    outside.write_text("private, changed\n", encoding="utf-8")
    payload = stop(repo)
    assert payload is None or "private" not in json.dumps(payload)


def test_abandoned_snapshots_are_pruned(repo: Path, creds: Credentials) -> None:
    prompt(repo)
    folder = snapshot.turn_dir(SESSION)
    assert folder.exists()
    snapshot.prune(now=folder.stat().st_mtime + snapshot.ABANDONED_SECONDS + 1)
    assert not folder.exists()
