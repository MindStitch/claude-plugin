"""Cards waiting to be shown at the next session start.

Cards are made on the server after a turn is sent, so they are shown later, never during a hook
that must return at once. The background sender stores them in ``~/.mindstitch/cards/inbox.json``
(a list of card objects); SessionStart shows them and empties the inbox.

The server has no cards endpoint yet (milestone M2 adds ``GET /cards/pending``), so for now
nothing fills the inbox and nothing is shown.
"""

from __future__ import annotations

import textwrap
import uuid
from pathlib import Path
from typing import Any

from mindstitch import store

MAX_SHOWN = 5
WIDTH = 88


def inbox() -> Path:
    return store.home() / "cards" / "inbox.json"


def add(cards: list[dict[str, Any]]) -> None:
    waiting = store.read_json(inbox(), [])
    if not isinstance(waiting, list):
        waiting = []
    store.write_json(inbox(), (waiting + cards)[-50:])


def take() -> list[dict[str, Any]]:
    claimed = inbox().with_name(f".inbox.{uuid.uuid4().hex}.json")
    try:
        store.replace(inbox(), claimed)
    except OSError:
        return []
    data = store.read_json(claimed, [])
    store.remove(claimed)
    return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []


def _clip(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def format_cards(cards: list[dict[str, Any]]) -> str:
    blocks = []
    for card in cards[:MAX_SHOWN]:
        lines = [
            f"Mindstitch · {_clip(card.get('title') or card.get('concept'), 80) or 'New concept'}"
        ]
        lines += textwrap.wrap(_clip(card.get("summary"), 300), WIDTH)
        if card.get("why_here"):
            lines += textwrap.wrap("Here: " + _clip(card["why_here"], 220), WIDTH)
        if card.get("url"):
            lines.append(f"More: {card['url']}")
        blocks.append("\n".join(lines))
    more = len(cards) - MAX_SHOWN
    if more > 0:
        blocks.append(f"…and {more} more on the website.")
    return "\n\n".join(blocks)
