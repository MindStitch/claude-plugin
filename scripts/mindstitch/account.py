"""Sign-in state shared by hooks, the sender and commands: signed out, update required, and
what the server last said about this device (``GET /api/v1/device/me``)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from mindstitch import VERSION, credentials, outbox, store, turns
from mindstitch.log import log

if TYPE_CHECKING:
    from mindstitch.api import Response


def mark_signed_out(token_id: str, reason: str) -> None:
    """The server rejected the token (401): forget it and everything queued for it. Only if the
    rejected token is still the current one (a newer sign-in must survive an old request)."""
    current = credentials.load()
    if current is not None and current.token_id != token_id:
        return
    credentials.delete()
    outbox.clear()
    turns.clear_sessions()
    store.set_state("signed_out", {"at": time.time(), "reason": reason, "announced": False})
    store.set_state("me", None)
    log(f"signed out: {reason}")


def signed_out() -> dict[str, Any] | None:
    value = store.get_state("signed_out")
    return value if isinstance(value, dict) else None


def mark_announced() -> None:
    value = signed_out()
    if value is not None:
        store.set_state("signed_out", {**value, "announced": True})


def mark_update_required(min_version: str | None, detail: str) -> None:
    store.set_state(
        "update_required", {"version": VERSION, "min_version": min_version, "detail": detail}
    )
    log(f"server needs a newer plugin: {detail or min_version}")


def update_required() -> dict[str, Any] | None:
    """Only for this plugin version: after an update the old notice no longer applies."""
    value = store.get_state("update_required")
    if isinstance(value, dict) and value.get("version") == VERSION:
        return value
    return None


def update_message(value: dict[str, Any]) -> str:
    minimum = value.get("min_version")
    needed = f" (the server needs {minimum} or later)" if minimum else ""
    return (
        f"Mindstitch: this plugin version ({VERSION}) is no longer supported{needed}, so "
        "nothing is being sent. Update the plugin from /plugin, then restart Claude Code."
    )


def apply_device_me(token_id: str, resp: Response) -> None:
    if resp.status == 200:
        store.set_state("signed_out", None)
        client = resp.data.get("client")
        if isinstance(client, dict) and client.get("supported") is False:
            mark_update_required(client.get("min_version"), str(client.get("detail") or ""))
        else:
            store.set_state("update_required", None)
        user = resp.data.get("user")
        org = resp.data.get("org")
        device = resp.data.get("device")
        server = resp.data.get("server")
        store.set_state(
            "me",
            {
                "at": time.time(),
                "email": user.get("email") if isinstance(user, dict) else "",
                "org": org.get("name") if isinstance(org, dict) else "",
                "role": resp.data.get("role", ""),
                "device": device.get("device_name") if isinstance(device, dict) else "",
                "token_hint": device.get("token_hint") if isinstance(device, dict) else "",
                "server_version": server.get("version") if isinstance(server, dict) else "",
            },
        )
    elif resp.status == 401:
        mark_signed_out(token_id, "the device was revoked or has expired")
    elif resp.status == 426:
        mark_update_required(resp.data.get("min_version"), resp.detail)
