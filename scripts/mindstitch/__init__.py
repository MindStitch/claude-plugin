"""Mindstitch plugin for Claude Code. Standard library only, Python 3.10+.

Hooks collect each turn's changes locally (no network): a snapshot of the project at the prompt
diffed at Stop in git repositories, the Edit/Write calls otherwise. The Stop hook seals each turn
into a local outbox, and a detached background process sends it. Nothing here may ever break a
coding session: hooks always exit 0, print nothing on failure, and log quietly to
``~/.mindstitch/logs``.
"""

import time

# When Python got here, for hook deadlines (hooks must finish within a second).
STARTED = time.monotonic()

VERSION = "0.1.0"
CLIENT_NAME = "claude-plugin"
CLIENT_HEADER_VALUE = f"{CLIENT_NAME}/{VERSION}"
