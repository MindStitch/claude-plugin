"""The three hooks. Each returns in well under a second and never raises (``main`` catches
everything), so a Mindstitch problem can't show up as a hook error in Claude Code.

- SessionStart: says (once) if you were signed out, if the plugin needs an update, or if cards
  are waiting; checks ``/device/me`` with a 0.4 s budget; starts the background sender, which
  re-checks and sends anything queued while offline.
- UserPromptSubmit: snapshots the project (git work trees; see ``snapshot``). No network.
- PostToolUse (Edit|Write|MultiEdit): collects the change locally. No network. Used when there
  is no snapshot, and to label which tool changed each file.
- Stop: diffs the project against the snapshot, seals the turn into the outbox and starts the
  background sender. Never waits for it.

Messages for you go in ``systemMessage`` (shown to the user, not added to Claude's context).
"""

from __future__ import annotations

import threading
import time
from typing import Any

from mindstitch import STARTED, VERSION, credentials, pause, project, settings, store
from mindstitch.log import log

# api (urllib), spawn (subprocess) and friends are imported inside the hooks that use them, so
# the PostToolUse hook, which runs on every edit, starts fast.

# Seconds for the sign-in check. Starting the hook already takes a few hundred ms on Windows;
# if the server is slower than this, the background run checks and the next session start says.
SESSION_START_BUDGET = 0.4


def record(event: str) -> None:
    """For ``doctor``: when each hook last ran."""
    store.set_state(f"hook-{event}", {"at": time.time(), "version": VERSION})


def _with_deadline(fn: Any, seconds: float) -> Any:
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["result"] = fn()
        except Exception as exc:
            log(f"session-start: check failed: {exc!r}")

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    return box.get("result")


def session_start(data: dict[str, Any]) -> dict[str, Any] | None:
    from mindstitch import account, api, cards, spawn

    record("SessionStart")
    if settings.disabled():
        return None
    creds = credentials.load()
    checked = False
    # Only when a session really starts or resumes; /clear and compaction happen mid-session.
    if creds is not None and data.get("source", "startup") in {"startup", "resume"}:
        signed_in = creds

        def check() -> api.Response | None:
            try:
                return api.call(
                    "GET",
                    signed_in.server,
                    "/api/v1/device/me",
                    token=signed_in.token,
                    timeout=SESSION_START_BUDGET,
                )
            except api.Offline:
                return None

        resp = _with_deadline(check, SESSION_START_BUDGET)
        if isinstance(resp, api.Response):
            checked = True
            account.apply_device_me(signed_in.token_id, resp)
            creds = credentials.load()

    messages: list[str] = []
    gone = account.signed_out()
    if gone and not gone.get("announced"):
        messages.append(
            f"Mindstitch: you were signed out ({gone.get('reason', 'token rejected')}), so "
            "nothing is being sent. Run /mindstitch:login to sign in again."
        )
        account.mark_announced()
    elif creds is None and not gone and not store.get_state("welcome-shown"):
        messages.append("Mindstitch is installed but not signed in. Run /mindstitch:login.")
        store.set_state("welcome-shown", {"at": time.time()})
    update = account.update_required()
    if update:
        messages.append(account.update_message(update))
    waiting = cards.take()
    if waiting:
        messages.append(cards.format_cards(waiting))

    if creds is not None:
        # The sender re-checks the sign-in if we ran out of time, then sends anything queued.
        spawn.spawn("sender", *([] if checked else ["--refresh"]))
    if messages:
        return {"systemMessage": "\n\n".join(messages)}
    return None


def user_prompt_submit(data: dict[str, Any]) -> None:
    """Prints nothing: on this event, Claude Code would add printed text to Claude's context."""
    from mindstitch import snapshot

    record("UserPromptSubmit")
    if settings.disabled() or credentials.load() is None:
        return
    session_id = str(data.get("session_id") or "")
    root = project.root_for(data)
    if pause.is_paused(session_id, root):
        return
    snapshot.begin(
        session_id,
        str(data.get("prompt_id") or ""),
        root,
        until=STARTED + snapshot.BEGIN_UNTIL,
    )


def post_tool_use(data: dict[str, Any]) -> None:
    from mindstitch import collect

    record("PostToolUse")
    if settings.disabled() or credentials.load() is None:
        return
    session_id = str(data.get("session_id") or "")
    root = project.root_for(data)
    if pause.is_paused(session_id, root):
        return
    change = collect.build_change(data, root)
    if change is not None:
        collect.append(session_id, change)


def stop(data: dict[str, Any]) -> None:
    from mindstitch import outbox, snapshot, spawn, turns

    record("Stop")
    session_id = str(data.get("session_id") or "")
    creds = credentials.load()
    if settings.disabled() or creds is None:
        turns.discard(session_id)
        return
    root = project.root_for(data)
    if pause.is_paused(session_id, root):
        turns.discard(session_id)
        return
    result = snapshot.finish(session_id, root, until=STARTED + snapshot.FINISH_UNTIL)
    message = str(data.get("last_assistant_message") or "") if settings.send_agent_message() else ""
    queued = turns.seal(session_id, message, creds, result)
    if queued or outbox.count():
        spawn.spawn("sender")
