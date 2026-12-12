"""The background sender: sends queued turns to ``POST /api/v1/ingest``.

Started detached by the Stop and SessionStart hooks; only one runs at a time (a lock file). It
never shows anything; what it learns (signed out, update required, offline) is kept in state
files that the next session start, ``status`` and ``doctor`` report.

| Answer       | What happens                                                                |
|--------------|-----------------------------------------------------------------------------|
| 202          | sent; removed from the queue                                                |
| 401          | signed out: token and queue deleted; said once at the next session start   |
| 413          | the largest change is dropped (logged) and the rest is sent                 |
| 422, 403, 4xx| can never succeed: dropped (logged)                                         |
| 426          | plugin too old: nothing more is sent until it is updated                    |
| 429          | waits ``Retry-After`` (up to 30 s here, otherwise until a later run)        |
| 5xx, offline | kept; retried after the next turn or session start, same idempotency key   |
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from mindstitch import account, api, credentials, outbox, store, turns
from mindstitch.credentials import Credentials
from mindstitch.log import error, log

LOCK_STALE_SECONDS = 600
MAX_RUN_SECONDS = 300
MAX_INLINE_WAIT = 30.0
MAX_ATTEMPTS_PER_TURN = 20
INGEST = "/api/v1/ingest"
DEVICE_ME = "/api/v1/device/me"


def _lock_path() -> Path:
    return store.home() / "sender.lock"


@contextlib.contextmanager
def lock() -> Iterator[bool]:
    path = _lock_path()
    store.ensure_dir(path.parent)
    with contextlib.suppress(OSError):
        if time.time() - path.stat().st_mtime > LOCK_STALE_SECONDS:
            path.unlink()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        yield False
        return
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        yield True
    finally:
        store.remove(path)


def _touch_lock() -> None:
    with contextlib.suppress(OSError):
        os.utime(_lock_path())


def refresh(creds: Credentials, timeout: float = 10.0) -> api.Response | None:
    """Ask the server who this device is; record signed-out / update-required."""
    try:
        resp = api.call("GET", creds.server, DEVICE_ME, token=creds.token, timeout=timeout)
    except api.Offline as exc:
        store.set_state("offline", {"since": time.time(), "error": str(exc)[:200]})
        return None
    store.set_state("offline", None)
    account.apply_device_me(creds.token_id, resp)
    return resp


def send_one(
    item: outbox.Item, creds: Credentials, sleep: Callable[[float], None] = time.sleep
) -> str:
    """Send one queued turn. Returns "next" (go on) or "stop" (stop this run)."""
    for _ in range(MAX_ATTEMPTS_PER_TURN):
        dropped = turns.fit(item.payload)
        if dropped:
            log(f"send: dropped {len(dropped)} change(s) over the size limit: {', '.join(dropped)}")
        if not item.payload.get("changes"):
            log(f"send: turn {item.key} has nothing left to send; dropped")
            outbox.remove(item)
            return "next"
        if dropped:
            item.save()
        try:
            resp = api.call(
                "POST",
                creds.server,
                INGEST,
                token=creds.token,
                json_body=item.payload,
                idempotency_key=item.key,
                timeout=20.0,
            )
        except api.Offline as exc:
            store.set_state("offline", {"since": time.time(), "error": str(exc)[:200]})
            log(f"send: server unreachable, {outbox.count()} turn(s) kept: {exc}")
            return "stop"
        store.set_state("offline", None)
        status = resp.status

        if status in {200, 202}:
            outbox.remove(item)
            replayed = resp.headers.get("idempotent-replayed") == "true"
            store.set_state("last_sent", {"at": time.time(), "event_id": resp.data.get("event_id")})
            log(f"send: turn {item.key} accepted{' (already received)' if replayed else ''}")
            return "next"
        if status == 401:
            account.mark_signed_out(creds.token_id, "the device was revoked or has expired")
            return "stop"
        if status == 426:
            account.mark_update_required(resp.data.get("min_version"), resp.detail)
            return "stop"
        if status == 429:
            wait = resp.retry_after()
            if wait <= MAX_INLINE_WAIT:
                log(f"send: rate limited, waiting {wait:.0f}s")
                sleep(wait)
                continue
            store.set_state("retry_after_until", time.time() + wait)
            log(f"send: rate limited for {wait:.0f}s; will retry later")
            return "stop"
        if status == 413:
            path = turns.drop_largest(item.payload)
            log(f"send: 413 from server; dropped the largest change ({path}) and retrying")
            item.save()
            continue
        if status >= 500:
            log(f"send: server error {status}; turn kept for later")
            return "stop"
        # 400, 403, 404, 422 ...: this turn can never be accepted.
        error(f"send: turn {item.key} rejected with {status}: {resp.detail[:300]}")
        outbox.remove(item)
        return "next"
    log(f"send: turn {item.key} still not sent after {MAX_ATTEMPTS_PER_TURN} attempts")
    return "stop"


def drain(creds: Credentials, deadline: float, sleep: Callable[[float], None] = time.sleep) -> None:
    while time.time() < deadline:
        items = outbox.items()
        if not items:
            return
        for item in items:
            if time.time() >= deadline:
                return
            _touch_lock()
            if item.server != creds.server or item.token_id != creds.token_id:
                log(f"send: dropped turn {item.key} queued for another sign-in")
                outbox.remove(item)
                continue
            if send_one(item, creds, sleep) == "stop":
                return


def run(do_refresh: bool = False, sleep: Callable[[float], None] = time.sleep) -> None:
    with lock() as acquired:
        if not acquired:
            return
        creds = credentials.load()
        if creds is None:
            return
        if do_refresh:
            resp = refresh(creds)
            if resp is not None and resp.status == 401:
                return
        if account.update_required():
            return
        until = store.get_state("retry_after_until")
        if isinstance(until, (int, float)) and time.time() < until:
            return
        store.set_state("retry_after_until", None)
        try:
            turns.seal_stale(creds)
        except Exception as exc:
            error(f"send: sealing stale sessions failed: {exc!r}")
        drain(creds, time.time() + MAX_RUN_SECONDS, sleep)
