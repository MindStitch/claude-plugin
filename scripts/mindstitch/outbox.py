"""The offline queue: sealed turns waiting to be sent, one JSON file each in
``~/.mindstitch/outbox``. At most 500 turns and 7 days; older ones are dropped.

Each item keeps the idempotency key it got when the turn was sealed, so a resend after a lost
response or an outage is recognised by the server and never creates a duplicate.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from mindstitch import store
from mindstitch.log import log

MAX_ITEMS = 500
MAX_AGE_SECONDS = 7 * 24 * 3600
_last_stamp = 0


class Item:
    """One queued turn. (A plain class: dataclasses is slow to import in a hook.)"""

    def __init__(
        self,
        path: Path,
        key: str,
        created_at: float,
        server: str,
        token_id: str,
        payload: dict[str, Any],
    ) -> None:
        self.path = path
        self.key = key
        self.created_at = created_at
        self.server = server
        self.token_id = token_id
        self.payload = payload

    def save(self) -> None:
        store.write_json(
            self.path,
            {
                "key": self.key,
                "created_at": self.created_at,
                "server": self.server,
                "token_id": self.token_id,
                "payload": self.payload,
            },
        )


def folder() -> Path:
    return store.home() / "outbox"


def new_key() -> str:
    return str(uuid.uuid4())


def put(payload: dict[str, Any], server: str, token_id: str, now: float | None = None) -> Item:
    global _last_stamp
    stamp = time.time_ns() if now is None else int(now * 1e9)
    # The clock can tick coarsely (about 15 ms on Windows before Python 3.11): keep names unique
    # and increasing within this process.
    stamp = max(stamp, _last_stamp + 1)
    _last_stamp = stamp
    now = stamp / 1e9
    key = new_key()
    item = Item(
        # Nanoseconds in the name keep turns in order (two can be sealed in one millisecond).
        path=folder() / f"{stamp:020d}-{key}.json",
        key=key,
        created_at=now,
        server=server,
        token_id=token_id,
        payload=payload,
    )
    item.save()
    prune(now)
    return item


def _load(path: Path) -> Item | None:
    data = store.read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
        return None
    try:
        return Item(
            path=path,
            key=str(data["key"]),
            created_at=float(data["created_at"]),
            server=str(data["server"]),
            token_id=str(data["token_id"]),
            payload=data["payload"],
        )
    except (KeyError, TypeError, ValueError):
        return None


def paths() -> list[Path]:
    try:
        return sorted(p for p in folder().iterdir() if p.suffix == ".json" and p.name[0] != ".")
    except OSError:
        return []


def items() -> list[Item]:
    """Oldest first. Unreadable files are removed."""
    out: list[Item] = []
    for path in paths():
        item = _load(path)
        if item is None:
            log(f"outbox: removed unreadable {path.name}")
            store.remove(path)
        else:
            out.append(item)
    return out


def count() -> int:
    return len(paths())


def prune(now: float | None = None) -> int:
    """Drop turns older than 7 days, then the oldest beyond 500. Returns how many were dropped."""
    now = time.time() if now is None else now
    dropped = 0
    remaining: list[Path] = []
    for path in paths():
        try:
            created_ns = int(path.name.split("-", 1)[0])
        except ValueError:
            created_ns = 0
        if now - created_ns / 1e9 > MAX_AGE_SECONDS:
            store.remove(path)
            dropped += 1
        else:
            remaining.append(path)
    for path in remaining[: max(0, len(remaining) - MAX_ITEMS)]:
        store.remove(path)
        dropped += 1
    if dropped:
        log(f"outbox: dropped {dropped} old turn(s) (limits: {MAX_ITEMS} turns, 7 days)")
    return dropped


def remove(item: Item) -> None:
    store.remove(item.path)


def clear() -> int:
    n = 0
    for path in paths():
        store.remove(path)
        n += 1
    return n
