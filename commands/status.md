---
description: Show whether Mindstitch is signed in, what it sends, and the offline queue
allowed-tools: Bash(sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli *)
disable-model-invocation: true
---
!`sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli status --session "${CLAUDE_SESSION_ID}"`

The text above is the output of the Mindstitch plugin's `status` command. Show it to the user exactly as written, in a plain text code block, and do nothing else.
