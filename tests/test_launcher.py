"""The real launcher, as Claude Code runs it: ``sh run.sh hook <event>`` with JSON on stdin, from a
plugin folder whose path has spaces and non-ASCII letters. Checks Python discovery, UTF-8 on
stdin/stdout whatever the console encoding, exit code 0, and that each hook takes under a second."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import LINES, TOKEN, FakeServer, write
from mindstitch import credentials, outbox
from mindstitch.credentials import Credentials

SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(SH is None, reason="needs a POSIX sh (Git Bash on Windows)")
REPO = Path(__file__).resolve().parent.parent
HOOK_BUDGET = 1.0  # seconds


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    root = tmp_path / "plugins dir" / "mindstitch plügin"
    shutil.copytree(
        REPO / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    return root


def run(
    plugin: Path, args: list[str], stdin: bytes = b"", env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[bytes], float]:
    full_env = {**os.environ, "MINDSTITCH_PYTHON": sys.executable, **(env or {})}
    # Claude Code passes ${CLAUDE_PLUGIN_ROOT} with forward slashes on Windows.
    script = str(plugin / "scripts" / "run.sh").replace("\\", "/")
    start = time.perf_counter()
    proc = subprocess.run(
        [str(SH), script, *args], input=stdin, capture_output=True, env=full_env, timeout=60
    )
    return proc, time.perf_counter() - start


def fastest(
    plugin: Path, args: list[str], stdin: bytes, env: dict[str, str] | None = None
) -> float:
    run(plugin, args, stdin, env)  # first run compiles bytecode
    return min(run(plugin, args, stdin, env)[1] for _ in range(3))


def test_hooks_end_to_end_with_spaces_and_utf8(
    plugin: Path, project: Path, server: FakeServer, creds: Credentials
) -> None:
    target = project / "src" / "héllo wörld.py"
    target.parent.mkdir()
    target.write_text("greeting = '日本語'\n", encoding="utf-8")
    event = {
        "session_id": "sess-1",
        "cwd": str(project),
        "hook_event_name": "PostToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": str(target), "content": "greeting = '日本語'\n"},
        "tool_response": {"type": "create", "originalFile": None, "structuredPatch": []},
    }
    proc, _ = run(plugin, ["hook", "post-tool-use"], json.dumps(event, ensure_ascii=False).encode())
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
    proc, _ = run(
        plugin,
        ["hook", "stop"],
        json.dumps(
            {"session_id": "sess-1", "cwd": str(project), "last_assistant_message": "Fertig ✓"},
            ensure_ascii=False,
        ).encode(),
        env={"MINDSTITCH_SEND_AGENT_MESSAGE": "1"},  # off by default
    )
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
    # The Stop hook started the detached sender, which delivers the turn on its own.
    deadline = time.time() + 20
    while not server.calls("/api/v1/ingest") and time.time() < deadline:
        time.sleep(0.1)
    [req] = server.calls("/api/v1/ingest")
    body = req.json()
    change = body["changes"][0]
    assert change["path"] == "src/héllo wörld.py"
    assert change["hunks"][0]["lines"] == ["+greeting = '日本語'"]
    assert body["agent_message"] == "Fertig ✓"
    assert body["project"] == "my projét"
    while outbox.count() and time.time() < deadline:
        time.sleep(0.1)
    assert outbox.count() == 0


def test_session_start_message_is_ascii_json(plugin: Path) -> None:
    proc, _ = run(plugin, ["hook", "session-start"], b'{"source": "startup"}')
    assert proc.returncode == 0
    data = json.loads(proc.stdout.decode("ascii"))
    assert "not signed in" in data["systemMessage"]


def test_hooks_are_fast(
    plugin: Path, project: Path, repo: Path, server: FakeServer, creds: Credentials
) -> None:
    target = project / "a.py"
    target.write_text("x = 2\n", encoding="utf-8")
    edit = json.dumps(
        {
            "session_id": "fast",
            "cwd": str(project),
            "tool_name": "Edit",
            "tool_input": {"file_path": str(target), "old_string": "x = 1", "new_string": "x = 2"},
            "tool_response": {"originalFile": "x = 1\n"},
        }
    ).encode()
    stop = json.dumps({"session_id": "fast", "cwd": str(project)}).encode()
    # A real git repository: the prompt takes a snapshot, Stop diffs it.
    in_repo = {"CLAUDE_PROJECT_DIR": str(repo)}
    prompt_event = json.dumps({"session_id": "git", "prompt_id": "p", "cwd": str(repo)}).encode()
    stop_in_repo = json.dumps({"session_id": "git", "cwd": str(repo)}).encode()

    def snapshot_turn() -> tuple[float, float]:
        _, begin = run(plugin, ["hook", "user-prompt-submit"], prompt_event, in_repo)
        write(repo, "src/calc.py", LINES + f"# {time.time()}\n")  # a Bash-made change
        _, end = run(plugin, ["hook", "stop"], stop_in_repo, in_repo)
        return begin, end

    snapshot_turn()  # first run compiles bytecode
    turns = [snapshot_turn() for _ in range(3)]
    timings = {
        "post-tool-use": fastest(plugin, ["hook", "post-tool-use"], edit),
        "stop": fastest(plugin, ["hook", "stop"], stop),
        "session-start": fastest(plugin, ["hook", "session-start"], b"{}"),
        "user-prompt-submit (git)": min(begin for begin, _ in turns),
        "stop (git)": min(end for _, end in turns),
    }
    print(timings)
    assert all(seconds < HOOK_BUDGET for seconds in timings.values()), timings


def test_a_bash_made_change_reaches_the_server(
    plugin: Path, repo: Path, server: FakeServer, creds: Credentials
) -> None:
    """The whole path as Claude Code runs it, with the real time budget: snapshot at the prompt,
    a file rewritten by a script (no Edit tool), Stop, and the background sender."""
    env = {"CLAUDE_PROJECT_DIR": str(repo)}
    event = {"session_id": "bash", "prompt_id": "p1", "cwd": str(repo), "prompt": "go"}
    proc, _ = run(plugin, ["hook", "user-prompt-submit"], json.dumps(event).encode(), env)
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
    write(repo, "src/calc.py", LINES.replace("line 5\n", "line five\n"))
    proc, _ = run(plugin, ["hook", "stop"], json.dumps(event).encode(), env)
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
    deadline = time.time() + 20
    while not server.calls("/api/v1/ingest") and time.time() < deadline:
        time.sleep(0.1)
    [req] = server.calls("/api/v1/ingest")
    [change] = req.json()["changes"]
    assert change["path"] == "src/calc.py"
    assert change["tool"] == "Bash"
    assert change["hunks"][0]["lines"][4:6] == ["-line 5", "+line five"]


def test_bad_input_and_crashes_never_fail_the_hook(plugin: Path) -> None:
    for args in (["hook", "stop"], ["hook", "post-tool-use"], ["hook", "nonsense"], []):
        proc, _ = run(plugin, args, b"\xff\xfe not json")
        assert proc.returncode == 0
        assert proc.stdout == b"" and proc.stderr == b""


def test_cli_prints_utf8_text(plugin: Path, project: Path, server: FakeServer) -> None:
    credentials.save(Credentials(server=server.url, token=TOKEN, org={"name": "Acme"}))
    proc, _ = run(plugin, ["cli", "status"])
    assert proc.returncode == 0
    text = proc.stdout.decode("utf-8")
    assert "Signed in as dev@example.com in Acme" in text
    assert "token …bbbb" in text


def test_finds_python_without_help(plugin: Path, home: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "MINDSTITCH_PYTHON"}
    proc = subprocess.run(
        [str(SH), str(plugin / "scripts" / "run.sh").replace("\\", "/"), "cli", "nope"],
        capture_output=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0
    assert proc.stdout.decode("utf-8").startswith("Usage:")
    cached = (home / "python").read_text(encoding="utf-8").strip()
    assert Path(cached).is_file()


def test_no_python_is_reported_for_commands_and_silent_for_hooks(
    plugin: Path, tmp_path: Path
) -> None:
    empty = tmp_path / "empty bin"
    empty.mkdir()
    # Keep the shell's own tools but no Python: a PATH with only sh's folder.
    env = {
        "PATH": os.pathsep.join([str(Path(str(SH)).parent), str(empty)]),
        "MINDSTITCH_HOME": str(tmp_path / "h"),
        "HOME": str(tmp_path),
    }
    if any(
        (Path(str(SH)).parent / name).exists()
        for name in ("python3", "python", "python.exe", "py.exe")
    ):
        pytest.skip("Python lives next to sh here")
    proc = subprocess.run(
        [str(SH), str(plugin / "scripts" / "run.sh").replace("\\", "/"), "cli", "status"],
        capture_output=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0
    assert b"needs Python 3.10" in proc.stdout
    proc = subprocess.run(
        [str(SH), str(plugin / "scripts" / "run.sh").replace("\\", "/"), "hook", "stop"],
        input=b"{}",
        capture_output=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
