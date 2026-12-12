"""SessionStart messages, the hook entry point (UTF-8, never fails), and hook speed."""

import json
import socket
import time
from collections.abc import Iterator

import pytest

from conftest import TOKEN, FakeServer, device_me
from mindstitch import account, cards, credentials, hooks, main, outbox, store
from mindstitch.credentials import Credentials


def test_not_signed_in_says_so_once(spawned: list[tuple[str, ...]]) -> None:
    first = hooks.session_start({"source": "startup"})
    assert first == {
        "systemMessage": "Mindstitch is installed but not signed in. Run /mindstitch:login."
    }
    assert hooks.session_start({"source": "startup"}) is None
    assert spawned == []


def test_signed_in_and_fine_is_silent_and_starts_sender(
    server: FakeServer, creds: Credentials, spawned: list[tuple[str, ...]]
) -> None:
    assert hooks.session_start({"source": "startup"}) is None
    assert server.calls("/api/v1/device/me")[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert spawned == [("sender",)]  # checked in time: no second check needed
    assert store.get_state("me")["email"] == "dev@example.com"


def test_revoked_device_is_announced_once(
    server: FakeServer, creds: Credentials, spawned: list[tuple[str, ...]]
) -> None:
    outbox.put({"changes": []}, creds.server, creds.token_id)
    server.queue("GET", "/api/v1/device/me", 401, {"detail": "Not signed in"})
    result = hooks.session_start({"source": "startup"})
    assert result is not None
    assert "signed out" in result["systemMessage"]
    assert "/mindstitch:login" in result["systemMessage"]
    assert credentials.load() is None
    assert outbox.count() == 0
    assert hooks.session_start({"source": "startup"}) is None  # once
    assert spawned == []


def test_signed_out_by_the_sender_is_announced_at_next_start(creds: Credentials) -> None:
    account.mark_signed_out(creds.token_id, "the device was revoked or has expired")
    result = hooks.session_start({"source": "startup"})
    assert result is not None and "revoked" in result["systemMessage"]
    assert hooks.session_start({"source": "resume"}) is None


def test_update_required_is_shown(server: FakeServer, creds: Credentials) -> None:
    server.queue("GET", "/api/v1/device/me", 200, device_me(supported=False, min_version="0.4.0"))
    result = hooks.session_start({"source": "startup"})
    assert result is not None
    assert "0.4.0" in result["systemMessage"] and "Update" in result["systemMessage"]


def test_waiting_cards_are_shown_once(server: FakeServer, creds: Credentials) -> None:
    cards.add(
        [{"title": "JWT refresh tokens", "summary": "Short-lived access…", "why_here": "auth.py"}]
    )
    result = hooks.session_start({"source": "startup"})
    assert result is not None and "JWT refresh tokens" in result["systemMessage"]
    assert hooks.session_start({"source": "startup"}) is None


@pytest.fixture
def black_hole() -> Iterator[str]:
    """A server that accepts connections and never answers."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    sock.close()


def test_session_start_returns_in_under_a_second_when_server_hangs(
    black_hole: str, spawned: list[tuple[str, ...]]
) -> None:
    credentials.save(Credentials(server=black_hole, token=TOKEN))
    start = time.perf_counter()
    assert hooks.session_start({"source": "startup"}) is None
    assert time.perf_counter() - start < 1.0
    assert spawned == [("sender", "--refresh")]  # the background run checks instead


def test_run_hook_never_fails_and_prints_ascii_json(monkeypatch: pytest.MonkeyPatch) -> None:
    assert main.run_hook("stop", b"not json at all") == b""
    assert main.run_hook("unknown-event", b"{}") == b""

    def boom(data: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setitem(main.HOOKS, "stop", boom)
    assert main.run_hook("stop", b"{}") == b""
    log = (store.home() / "logs" / "mindstitch.log").read_text(encoding="utf-8")
    assert "hook stop failed" in log

    monkeypatch.setitem(main.HOOKS, "stop", lambda data: {"systemMessage": "café 🙂"})
    out = main.run_hook("stop", b"{}")
    out.decode("ascii")  # escaped, whatever the console encoding
    assert json.loads(out) == {"systemMessage": "café 🙂"}


def test_hook_input_is_read_as_utf8_bytes() -> None:
    raw = json.dumps({"session_id": "s", "cwd": "C:\\Users\\Zoë\\projét"}, ensure_ascii=False)
    assert main.read_hook_input(raw.encode("utf-8"))["cwd"] == "C:\\Users\\Zoë\\projét"
    assert main.read_hook_input(b"\xff\xfe garbage") == {}


def test_hooks_record_when_they_ran(creds: Credentials) -> None:
    hooks.stop({"session_id": "s"})
    assert store.get_state("hook-Stop")["version"] == "0.1.0"
