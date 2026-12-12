"""Start a detached background process (the sender, the sign-in poller) and return at once.

The child gets no inherited pipes, so Claude Code doesn't wait for it, and it keeps running
after the hook (and Claude Code) exit.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mindstitch import store
from mindstitch.log import error

ENTRY = Path(__file__).resolve().parent.parent / "mindstitch_run.py"

# Windows process creation flags.
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def command(*args: str) -> list[str]:
    return [sys.executable, "-I", "-X", "utf8", str(ENTRY), *args]


def spawn(*args: str) -> bool:
    cmd = command(*args)
    cwd = store.ensure_dir(store.home())
    try:
        if os.name == "nt":
            flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
            try:
                # Leave Claude Code's job object if allowed, so closing it can't kill us.
                _popen(cmd, cwd, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB)
            except OSError:
                _popen(cmd, cwd, creationflags=flags)
        else:
            _popen(cmd, cwd, start_new_session=True)
        return True
    except OSError as exc:
        error(f"spawn {args[:1]} failed: {exc!r}")
        return False


def _popen(cmd: list[str], cwd: Path, **kwargs: object) -> None:
    subprocess.Popen(  # noqa: S603 (our own interpreter and script)
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **kwargs,  # type: ignore[call-overload]
    )
