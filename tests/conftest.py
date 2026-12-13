"""Shared fixtures: an isolated ``MINDSTITCH_HOME``, a project folder, a fake Mindstitch server,
and recorded (not real) background processes."""

from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from mindstitch import credentials, hooks, spawn
from mindstitch.credentials import Credentials

TOKEN = "ms_" + "0123456789abcdef0123456789abcdef" + "_" + "A" * 20 + "b" * 23


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "mindstitch home"
    monkeypatch.setenv("MINDSTITCH_HOME", str(path))
    for var in (
        "MINDSTITCH_SERVER",
        "MINDSTITCH_DISABLED",
        "MINDSTITCH_SEND_AGENT_MESSAGE",
        "MINDSTITCH_ALLOW_INSECURE",
        "CLAUDE_CODE_SESSION_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MINDSTITCH_NO_BROWSER", "1")
    return path


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git project (just a .git folder) whose path has a space and non-ASCII letters."""
    root = tmp_path / "my projét"
    (root / ".git").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    monkeypatch.chdir(root)
    return root


def git(root: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(root), *args],  # noqa: S607
        capture_output=True,
        check=True,
    )
    return out.stdout.decode("utf-8")


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


LINES = "".join(f"line {i}\n" for i in range(1, 41))  # 40 lines


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real git repository with one commit, in a folder with a space and non-ASCII letters."""
    root = tmp_path / "my repö"
    root.mkdir()
    git(root, "init", "-q")
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.com"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
    ):
        git(root, "config", key, value)
    write(root, "src/calc.py", LINES)
    write(root, "src/keep.py", "keep = True\n")
    write(root, "docs/old.md", "# Old\n\nGoing away.\n")
    write(root, ".gitignore", "build/\n*.log\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    monkeypatch.chdir(root)
    return root


@pytest.fixture(autouse=True)
def hook_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each hook is a new process, and its time budget counts from Python's start: start the
    clock at each test, not when pytest imported the plugin."""
    monkeypatch.setattr(hooks, "STARTED", time.monotonic())


@pytest.fixture(autouse=True)
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> bool:
        calls.append(args)
        return True

    monkeypatch.setattr(spawn, "spawn", fake)
    return calls


@dataclass
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


Reply = tuple[int, dict[str, Any] | None, dict[str, str]]


@dataclass
class FakeServer:
    """Records requests. Queued replies per (method, path) win; otherwise built-in defaults:
    ingest answers 202 and replays by Idempotency-Key, like the real server."""

    url: str = ""
    requests: list[Request] = field(default_factory=list)
    queued: dict[tuple[str, str], list[Reply | Callable[[Request], Reply]]] = field(
        default_factory=dict
    )
    events: dict[str, dict[str, Any]] = field(default_factory=dict)

    def queue(
        self,
        method: str,
        path: str,
        status: int,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.queued.setdefault((method, path), []).append((status, body, headers or {}))

    def calls(self, path: str) -> list[Request]:
        return [r for r in self.requests if r.path == path]

    def handle(self, req: Request) -> Reply:
        pending = self.queued.get((req.method, req.path))
        if pending:
            reply = pending.pop(0)
            return reply(req) if callable(reply) else reply
        if req.path == "/api/v1/ingest":
            key = req.headers.get("idempotency-key", "")
            if key in self.events:
                return 202, self.events[key], {"Idempotent-Replayed": "true"}
            self.events[key] = {"event_id": str(uuid.uuid4()), "status": "pending"}
            return 202, self.events[key], {}
        if req.path == "/api/v1/device/me":
            return 200, device_me(), {}
        if req.path == "/api/v1/health":
            return 200, {"status": "ok", "db": "ok"}, {}
        if req.path == "/api/v1/device/revoke":
            return 204, None, {}
        return 404, {"detail": "Not Found"}, {}


def device_me(supported: bool = True, min_version: str | None = None) -> dict[str, Any]:
    return {
        "user": {"email": "dev@example.com"},
        "org": {"id": str(uuid.uuid4()), "name": "Acme", "slug": "acme", "is_personal": False},
        "role": "member",
        "device": {
            "id": str(uuid.uuid4()),
            "device_name": "Claude Code on test",
            "client_name": "claude-plugin",
            "client_version": "0.1.0",
            "token_hint": "bbbb",
            "created_at": "2026-12-12T10:00:00Z",
            "last_used_at": None,
            "expires_at": "2027-03-12T10:00:00Z",
        },
        "server": {"version": "0.1.0", "min_client_versions": {"claude-plugin": "0.1.0"}},
        "client": {"supported": supported, "detail": "", "min_version": min_version},
    }


@pytest.fixture
def server() -> Iterator[FakeServer]:
    fake = FakeServer()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            req = Request(
                self.command,
                self.path,
                {k.lower(): v for k, v in self.headers.items()},
                self.rfile.read(length),
            )
            fake.requests.append(req)
            status, body, headers = fake.handle(req)
            payload = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _serve

        def log_message(self, *args: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    yield fake
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def creds(server: FakeServer) -> Credentials:
    signed_in = Credentials(
        server=server.url, token=TOKEN, email="dev@example.com", org={"name": "Acme"}
    )
    credentials.save(signed_in)
    return signed_in


def unused_url() -> str:
    """A local URL with nothing listening (connection refused at once)."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"
