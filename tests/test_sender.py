"""The background sender against a fake server: headers, idempotency, offline queue, and the
401 / 413 / 422 / 426 / 429 / 5xx answers."""

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import TOKEN, FakeServer, unused_url
from mindstitch import account, credentials, outbox, sender, store
from mindstitch.credentials import Credentials

HUNK_LINE = re.compile(r"^[+\- ][^\r\n]*$")


def payload(*paths: str, lines: int = 1) -> dict[str, Any]:
    return {
        "session_id": "s1",
        "occurred_at": "2026-12-12T10:00:00+00:00",
        "project": "demo",
        "changes": [
            {
                "path": p,
                "tool": "Edit",
                "language": "python",
                "hunks": [{"old_start": 1, "new_start": 1, "lines": ["+x = 'é'"] * lines}],
            }
            for p in paths
        ],
        "agent_message": "done",
        "client_redactions": 0,
    }


def queue(creds: Credentials, *paths: str, lines: int = 1) -> outbox.Item:
    return outbox.put(payload(*paths, lines=lines), creds.server, creds.token_id)


def no_sleep(seconds: float) -> None:
    pass


def test_sends_with_exact_headers_and_removes(server: FakeServer, creds: Credentials) -> None:
    item = queue(creds, "a.py")
    sender.run()
    [req] = server.calls("/api/v1/ingest")
    assert req.method == "POST"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.headers["authorization"].startswith("Bearer ms_")
    assert req.headers["x-mindstitch-client"] == "claude-plugin/0.1.0"
    assert req.headers["idempotency-key"] == item.key
    assert req.headers["content-type"].startswith("application/json")
    body = req.json()
    assert body == payload("a.py")
    assert all(HUNK_LINE.match(x) for c in body["changes"] for h in c["hunks"] for x in h["lines"])
    assert outbox.count() == 0
    assert store.get_state("last_sent")["event_id"]


def test_offline_keeps_turns_and_resends_with_same_key_without_duplicates(
    server: FakeServer, creds: Credentials
) -> None:
    down = Credentials(server=unused_url(), token=TOKEN, email=creds.email, org=creds.org)
    credentials.save(down)
    first = queue(down, "a.py")
    second = queue(down, "b.py")
    sender.run()
    assert outbox.count() == 2
    assert store.get_state("offline")

    # The server comes back (same sign-in, new address in this test).
    for item in outbox.items():
        item.server = server.url
        item.save()
    credentials.save(creds)
    sender.run()
    assert outbox.count() == 0
    keys = [r.headers["idempotency-key"] for r in server.calls("/api/v1/ingest")]
    assert keys == [first.key, second.key]
    assert store.get_state("offline") is None

    # A resend after a lost response is recognised by the server: still 2 events.
    outbox.put(payload("a.py"), creds.server, creds.token_id).path.unlink()
    lost = outbox.Item(
        path=outbox.folder() / f"{time.time_ns():020d}-replay.json",
        key=first.key,
        created_at=time.time(),
        server=creds.server,
        token_id=creds.token_id,
        payload=first.payload,
    )
    lost.save()
    sender.run()
    assert len(server.events) == 2
    assert outbox.count() == 0


def test_401_signs_out_and_clears_queue(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    queue(creds, "b.py")
    server.queue("POST", "/api/v1/ingest", 401, {"detail": "Not signed in"})
    sender.run()
    assert credentials.load() is None
    assert outbox.count() == 0
    gone = account.signed_out()
    assert gone is not None and gone["announced"] is False


def test_401_for_an_old_token_does_not_sign_out_a_new_login(
    server: FakeServer, creds: Credentials
) -> None:
    newer = Credentials(server=creds.server, token=TOKEN[:-1] + "c", email="x")
    credentials.save(newer)
    account.mark_signed_out(creds.token_id, "revoked")
    assert credentials.load() == newer


def test_426_stops_sending_until_updated(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    server.queue("POST", "/api/v1/ingest", 426, {"detail": "too old", "min_version": "0.2.0"})
    sender.run()
    assert outbox.count() == 1
    assert account.update_required() == {
        "version": "0.1.0",
        "min_version": "0.2.0",
        "detail": "too old",
    }
    sender.run()  # nothing sent while the update is pending
    assert len(server.calls("/api/v1/ingest")) == 1


def test_429_short_wait_retries_with_retry_after(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    server.queue("POST", "/api/v1/ingest", 429, {"detail": "slow"}, {"Retry-After": "7"})
    waits: list[float] = []
    sender.run(sleep=waits.append)
    assert waits == [7.0]
    assert outbox.count() == 0
    keys = {r.headers["idempotency-key"] for r in server.calls("/api/v1/ingest")}
    assert len(keys) == 1


def test_429_long_wait_is_respected_by_later_runs(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    server.queue("POST", "/api/v1/ingest", 429, {"detail": "slow"}, {"Retry-After": "600"})
    sender.run(sleep=no_sleep)
    assert outbox.count() == 1
    sender.run(sleep=no_sleep)
    assert len(server.calls("/api/v1/ingest")) == 1  # second run waited
    store.set_state("retry_after_until", time.time() - 1)
    sender.run(sleep=no_sleep)
    assert outbox.count() == 0


def test_413_drops_the_largest_change_and_sends_the_rest(
    server: FakeServer, creds: Credentials
) -> None:
    item = queue(creds, "small.py")
    item.payload["changes"].append(payload("large.py", lines=500)["changes"][0])
    item.save()
    server.queue("POST", "/api/v1/ingest", 413, {"detail": "too large"})
    sender.run()
    first, second = server.calls("/api/v1/ingest")
    assert [c["path"] for c in first.json()["changes"]] == ["small.py", "large.py"]
    assert [c["path"] for c in second.json()["changes"]] == ["small.py"]
    assert second.headers["idempotency-key"] == item.key
    assert outbox.count() == 0
    log = (store.home() / "logs" / "mindstitch.log").read_text(encoding="utf-8")
    assert "large.py" in log


def test_oversized_turn_is_trimmed_before_sending(server: FakeServer, creds: Credentials) -> None:
    item = queue(creds, "a.py")
    item.payload["changes"].append(payload("big.py", lines=1)["changes"][0])
    item.payload["changes"][1]["hunks"][0]["lines"] = ["+" + "y" * 1999] * 200
    item.save()
    sender.run()
    [req] = server.calls("/api/v1/ingest")
    assert [c["path"] for c in req.json()["changes"]] == ["a.py"]
    assert len(req.body) < 256 * 1024


@pytest.mark.parametrize("status", [400, 403, 422])
def test_rejected_turns_are_dropped(server: FakeServer, creds: Credentials, status: int) -> None:
    queue(creds, "a.py")
    queue(creds, "b.py")
    server.queue("POST", "/api/v1/ingest", status, {"detail": "nope"})
    sender.run()
    assert outbox.count() == 0
    assert len(server.calls("/api/v1/ingest")) == 2


def test_server_error_keeps_the_turn(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    server.queue("POST", "/api/v1/ingest", 503, {"detail": "down"})
    sender.run()
    assert outbox.count() == 1


def test_turns_for_another_sign_in_are_dropped(server: FakeServer, creds: Credentials) -> None:
    outbox.put(payload("a.py"), creds.server, "someoneelse")
    outbox.put(payload("b.py"), "https://other.example", creds.token_id)
    sender.run()
    assert outbox.count() == 0
    assert server.calls("/api/v1/ingest") == []


def test_only_one_sender_runs_at_a_time(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    with sender.lock() as first:
        assert first
        sender.run()
        assert outbox.count() == 1
    sender.run()
    assert outbox.count() == 0


def test_stale_lock_is_taken_over(server: FakeServer, creds: Credentials) -> None:
    queue(creds, "a.py")
    lock = store.home() / "sender.lock"
    lock.write_text("123", encoding="utf-8")
    old = time.time() - sender.LOCK_STALE_SECONDS - 5
    import os

    os.utime(lock, (old, old))
    sender.run()
    assert outbox.count() == 0


def test_refresh_records_device_and_unsupported_client(
    server: FakeServer, creds: Credentials
) -> None:
    from conftest import device_me

    sender.run(do_refresh=True)
    me = store.get_state("me")
    assert me["email"] == "dev@example.com" and me["org"] == "Acme"
    server.queue("GET", "/api/v1/device/me", 200, device_me(supported=False, min_version="0.3.0"))
    queue(creds, "a.py")
    sender.run(do_refresh=True)
    update = account.update_required()
    assert update is not None and update["min_version"] == "0.3.0"
    assert outbox.count() == 1


def test_unicode_survives_the_round_trip(
    server: FakeServer, creds: Credentials, home: Path
) -> None:
    queue(creds, "naïve/日本.py")
    sender.run()
    [req] = server.calls("/api/v1/ingest")
    assert json.loads(req.body.decode("utf-8"))["changes"][0]["path"] == "naïve/日本.py"
