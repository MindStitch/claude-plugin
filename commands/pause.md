---
description: Pause Mindstitch for this session, or for this project with `project`
argument-hint: "[project]"
allowed-tools: Bash(sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli *)
disable-model-invocation: true
---
!`sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli pause $ARGUMENTS --session "${CLAUDE_SESSION_ID}"`

The text above is the output of the Mindstitch plugin's `pause` command. Show it to the user exactly as written, in a plain text code block, and do nothing else.
