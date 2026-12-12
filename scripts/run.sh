#!/bin/sh
# Mindstitch launcher: finds Python 3.10+ and runs the plugin.
#
#   sh run.sh hook <event>     a Claude Code hook (its JSON on stdin)
#   sh run.sh cli <command>    a /mindstitch:* command
#
# Always exits 0, so a missing Python can't show up as a hook error. Python is looked for in
# this order: $MINDSTITCH_PYTHON, python3, python, then "py -3" (the Windows launcher; on
# Windows "python3" is often only a Microsoft Store shortcut). The interpreter found is cached in
# ~/.mindstitch/python so later runs start it directly.

case "$0" in */*) here="${0%/*}" ;; *) here=. ;; esac
entry="$here/mindstitch_run.py"
data="${MINDSTITCH_HOME:-$HOME/.mindstitch}"
cache="$data/python"
mode="$1"

# Prints the interpreter's full path if "$@" is Python 3.10 or newer. Inside a virtual
# environment it prints the base interpreter: the plugin needs only the standard library, and on
# Windows a venv's python.exe is a launcher that starts a second process every time.
probe() {
  "$@" -c 'import os, sys
ok = sys.version_info >= (3, 10)
exe = getattr(sys, "_base_executable", "") or sys.executable
print((exe if os.path.isfile(exe) else sys.executable) if ok else "")
sys.exit(0 if ok else 1)' </dev/null 2>/dev/null
}

find_python() {
  if [ -n "$MINDSTITCH_PYTHON" ] && probe "$MINDSTITCH_PYTHON"; then return 0; fi
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && probe "$candidate"; then return 0; fi
  done
  if command -v py >/dev/null 2>&1 && probe py -3; then return 0; fi
  return 1
}

py=""
if [ -z "$MINDSTITCH_PYTHON" ] && [ -f "$cache" ]; then
  IFS= read -r py < "$cache" 2>/dev/null
fi
if [ -z "$py" ] || [ ! -f "$py" ]; then
  py=$(find_python) || py=""
  if [ -n "$py" ] && [ -z "$MINDSTITCH_PYTHON" ]; then
    [ -d "$data" ] || mkdir -p "$data" 2>/dev/null
    printf '%s\n' "$py" > "$cache" 2>/dev/null
  fi
fi

[ -d "$data/logs" ] || mkdir -p "$data/logs" 2>/dev/null

if [ -z "$py" ]; then
  if [ "$mode" = "cli" ]; then
    echo "Mindstitch needs Python 3.10 or newer, and none was found (tried python3, python, py -3)."
    echo "Install it from https://www.python.org/downloads/ (on Windows, tick \"Add python.exe to PATH\"),"
    echo "or set MINDSTITCH_PYTHON to its full path, then restart Claude Code."
  else
    cat >/dev/null 2>&1
    echo "$(date '+%Y-%m-%d %H:%M:%S') ERROR [run.sh] no Python 3.10+ found; hook $2 skipped" >> "$data/logs/mindstitch.log" 2>/dev/null
  fi
  exit 0
fi

PYTHONUTF8=1 "$py" -I -X utf8 "$entry" "$@" 2>>"$data/logs/stderr.log"
exit 0
