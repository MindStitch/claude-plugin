---
description: Sign in to Mindstitch in your browser (shows a code to approve)
argument-hint: "[--server https://your-server]"
allowed-tools: Bash(sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli *)
disable-model-invocation: true
---
!`sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli login $ARGUMENTS`

The text above is the output of the Mindstitch plugin's `login` command.

1. Show it to the user exactly as written, in a plain text code block.
2. Only if it contains a "Code:" line: the sign-in is now waiting for the user to approve it in
   the browser. Run this command with the Bash tool, with a timeout of 600000 ms:

   ```
   sh "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" cli login-wait
   ```

   and show its output to the user exactly as written.
3. Do nothing else.
