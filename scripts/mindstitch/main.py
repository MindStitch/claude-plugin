"""Entry point: ``mindstitch_run.py hook <event> | cli <command> ... | sender | login-poll``.

Hooks read Claude Code's JSON from stdin as UTF-8 bytes (Windows would otherwise decode it as
cp1252) and print at most one JSON object, ASCII-escaped, so the console encoding never matters.
Every mode exits 0; failures go to the log only.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from typing import Any

from mindstitch.log import error

# Modules are imported only by the mode that needs them: hooks run on every edit, and on Windows
# importing urllib/http (for the network) alone costs a few hundred milliseconds.


def _session_start(data: dict[str, Any]) -> dict[str, Any] | None:
    from mindstitch import hooks

    return hooks.session_start(data)


def _user_prompt_submit(data: dict[str, Any]) -> None:
    from mindstitch import hooks

    hooks.user_prompt_submit(data)


def _post_tool_use(data: dict[str, Any]) -> None:
    from mindstitch import hooks

    hooks.post_tool_use(data)


def _stop(data: dict[str, Any]) -> None:
    from mindstitch import hooks

    hooks.stop(data)


HOOKS: dict[str, Callable[[dict[str, Any]], dict[str, Any] | None]] = {
    "session-start": _session_start,
    "user-prompt-submit": _user_prompt_submit,
    "post-tool-use": _post_tool_use,
    "stop": _stop,
}


def read_hook_input(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def run_hook(event: str, raw: bytes) -> bytes:
    """Returns what to print (possibly nothing)."""
    handler = HOOKS.get(event)
    if handler is None:
        return b""
    try:
        result = handler(read_hook_input(raw))
    except Exception as exc:
        error(f"hook {event} failed: {exc!r}")
        return b""
    if not result:
        return b""
    return (json.dumps(result, ensure_ascii=True) + "\n").encode("ascii")


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else ""
    if mode == "hook":
        out = run_hook(argv[1] if len(argv) > 1 else "", sys.stdin.buffer.read())
        try:
            sys.stdout.buffer.write(out)
            sys.stdout.flush()
        except OSError:
            pass
        # Don't wait for anything left over (a timed-out check thread).
        os._exit(0)
    try:
        if mode == "cli":
            from mindstitch import cli

            text = cli.main(argv[1:])
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
            sys.stdout.flush()
        elif mode == "sender":
            from mindstitch import sender

            sender.run(do_refresh="--refresh" in argv)
        elif mode == "login-poll":
            from mindstitch import cli

            cli.login_poll()
    except Exception as exc:
        error(f"{mode} failed: {exc!r}")
        if mode == "cli":
            print("Mindstitch hit an unexpected error; see ~/.mindstitch/logs/mindstitch.log.")
    return 0
