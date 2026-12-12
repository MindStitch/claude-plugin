"""login (device flow), logout, status, pause/resume and doctor against a fake server."""

import os
import stat
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import TOKEN, FakeServer, unused_url
from mindstitch import account, cli, credentials, outbox, pause, settings, store
from mindstitch.credentials import Credentials

CODE: dict[str, Any] = {
    "device_code": "dev-code-secret",
    "user_code": "BCDF-GHJK",
    "verification_uri": "http://127.0.0.1/device/",
    "verification_uri_complete": "http://127.0.0.1/device/?user_code=BCDF-GHJK",
    "expires_in": 900,
    "interval": 5,
}
TOKEN_REPLY = {
    "access_token": TOKEN,
    "token_type": "Bearer",
    "user": {"email": "dev@example.com"},
    "org": {
        "id": "6b1c0f0e-0000-0000-0000-000000000000",
        "name": "Acme",
        "slug": "acme",
        "is_personal": False,
    },
}


def start_login(server: FakeServer, spawned: list[tuple[str, ...]]) -> str:
    server.queue("POST", "/api/v1/device/code", 200, CODE)
    out = cli.login(["--server", server.url])
    assert spawned == [("login-poll",)]
    return out


def test_login_shows_code_and_url_and_polls_in_background(
    server: FakeServer, spawned: list[tuple[str, ...]]
) -> None:
    out = start_login(server, spawned)
    assert "BCDF-GHJK" in out and CODE["verification_uri_complete"] in out
    [req] = server.calls("/api/v1/device/code")
    assert req.headers["x-mindstitch-client"] == "claude-plugin/0.1.0"
    assert "client_id=claude-plugin" in req.body.decode()
    assert "dev-code-secret" not in out  # the device code stays secret
    assert settings.load_config()["server"] == server.url

    server.queue("POST", "/api/v1/device/token", 400, {"error": "authorization_pending"})
    server.queue("POST", "/api/v1/device/token", 400, {"error": "slow_down", "interval": 10})
    server.queue("POST", "/api/v1/device/token", 400, {"error": "authorization_pending"})
    server.queue("POST", "/api/v1/device/token", 429, {"detail": "slow"}, {"Retry-After": "3"})
    server.queue("POST", "/api/v1/device/token", 200, TOKEN_REPLY)
    waits: list[float] = []
    cli.login_poll(sleep=waits.append)
    assert waits == [5.0, 5.0, 10.0, 10.0, 3.0, 10.0]
    body = server.calls("/api/v1/device/token")[0].body.decode()
    assert "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code" in body
    creds = credentials.load()
    assert creds is not None and creds.token == TOKEN and creds.server == server.url
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(credentials.path()).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(store.home()).st_mode) == 0o700
    assert not (store.home() / "login.json").exists()
    done = cli.login_wait([], sleep=lambda s: None)
    assert "Signed in as dev@example.com in organization Acme" in done


def test_slow_down_without_interval_adds_five_seconds(
    server: FakeServer, spawned: list[tuple[str, ...]]
) -> None:
    start_login(server, spawned)
    server.queue("POST", "/api/v1/device/token", 400, {"error": "slow_down"})
    server.queue("POST", "/api/v1/device/token", 400, {"error": "access_denied"})
    waits: list[float] = []
    cli.login_poll(sleep=waits.append)
    assert waits == [5.0, 10.0]
    assert credentials.load() is None
    assert "denied" in cli.login_wait([], sleep=lambda s: None)


def test_expired_code(server: FakeServer, spawned: list[tuple[str, ...]]) -> None:
    start_login(server, spawned)
    server.queue("POST", "/api/v1/device/token", 400, {"error": "expired_token"})
    cli.login_poll(sleep=lambda s: None)
    assert "expired" in cli.login_wait([], sleep=lambda s: None)


def test_a_newer_login_stops_the_old_poller(
    server: FakeServer, spawned: list[tuple[str, ...]]
) -> None:
    start_login(server, spawned)

    def replaced(seconds: float) -> None:
        store.write_json(store.home() / "login.json", {"id": "newer"})

    cli.login_poll(sleep=replaced)
    assert server.calls("/api/v1/device/token") == []


def test_login_wait_times_out_politely(server: FakeServer, spawned: list[tuple[str, ...]]) -> None:
    start_login(server, spawned)
    out = cli.login_wait(["--timeout", "0"], sleep=lambda s: None)
    assert "Still waiting" in out and "BCDF-GHJK" in out


def test_login_refuses_plain_http_to_remote_servers() -> None:
    out = cli.login(["--server", "http://mindstitch.example.com"])
    assert "plain HTTP" in out
    assert "Can't reach" in cli.login(["--server", unused_url()])


def test_login_when_already_signed_in(creds: Credentials) -> None:
    assert "Already signed in" in cli.login([])


def test_logout_revokes_and_deletes(server: FakeServer, creds: Credentials) -> None:
    outbox.put({"changes": []}, server.url, "x")
    out = cli.logout([])
    assert "revoked on the server" in out
    [req] = server.calls("/api/v1/device/revoke")
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert credentials.load() is None
    assert outbox.count() == 0
    assert cli.logout([]) == "You're not signed in."


def test_logout_when_server_is_down_still_deletes(server: FakeServer) -> None:
    credentials.save(Credentials(server=unused_url(), token=TOKEN))
    out = cli.logout([])
    assert "Devices page" in out
    assert credentials.load() is None


def test_status_signed_in(server: FakeServer, creds: Credentials, project: Path) -> None:
    out = cli.status(["--session", "s1"])
    assert "Signed in as dev@example.com in Acme" in out
    assert "Sending: on, for project my projét" in out
    assert "Offline queue: 0 turn(s) waiting" in out
    assert "Agent's final message: not sent (the default" in out
    store.write_json(store.home() / "config.json", {"send_agent_message": True})
    assert "Agent's final message: sent, secrets removed" in cli.status(["--session", "s1"])


def test_status_after_revocation_says_signed_out(server: FakeServer, creds: Credentials) -> None:
    server.queue("GET", "/api/v1/device/me", 401, {"detail": "Not signed in"})
    out = cli.status([])
    assert "Signed out" in out
    assert credentials.load() is None
    assert "Signed out" in cli.status([])
    gone = account.signed_out()
    assert gone is not None and gone["announced"] is True  # not repeated at session start


def test_status_not_signed_in() -> None:
    assert "Not signed in" in cli.status([])


def test_pause_and_resume_session_and_project(project: Path) -> None:
    assert "Paused for this session" in cli.pause_cmd(["--session", "s1"])
    assert pause.session_paused("s1")
    assert "Resumed for this session" in cli.resume_cmd(["--session", "s1"])
    assert not pause.session_paused("s1")
    assert "Paused for project my projét" in cli.pause_cmd(["project", "--session", "s1"])
    assert pause.project_paused(project)
    assert "still paused" in cli.resume_cmd(["--session", "s1"])
    assert "Resumed for project" in cli.resume_cmd(["project"])
    assert "Couldn't tell which session" in cli.pause_cmd([])


def test_doctor_reports_problems_with_fixes(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINDSTITCH_SERVER", server.url)
    out = cli.doctor([])
    assert "OK    Python" in out
    assert f"Server {server.url} is reachable" in out
    assert "FAIL  Not signed in" in out and "Run /mindstitch:login." in out
    assert "Hooks have never run" in out


def test_doctor_all_good(server: FakeServer, creds: Credentials, project: Path) -> None:
    for event in ("SessionStart", "PostToolUse", "Stop"):
        store.set_state(f"hook-{event}", {"at": time.time(), "version": "0.1.0"})
    out = cli.doctor(["--session", "s1"])
    assert "Signed in as dev@example.com in Acme" in out
    assert "Plugin 0.1.0 is supported" in out
    assert "Hooks are running" in out
    assert any(
        line.startswith("OK") and "Agent's final message: not sent (the default" in line
        for line in out.splitlines()
    )
    assert out.endswith("Everything looks fine.")


def test_unknown_command_lists_commands() -> None:
    assert cli.main(["nope"]).startswith("Usage:")
