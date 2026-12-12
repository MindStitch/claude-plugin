"""Mindstitch plugin for Claude Code. Standard library only, Python 3.10+.

Hooks collect the agent's edits locally (no network), the Stop hook seals each turn into a local
outbox, and a detached background process sends it. Nothing here may ever break a coding session:
hooks always exit 0, print nothing on failure, and log quietly to ``~/.mindstitch/logs``.
"""

VERSION = "0.1.0"
CLIENT_NAME = "claude-plugin"
CLIENT_HEADER_VALUE = f"{CLIENT_NAME}/{VERSION}"
