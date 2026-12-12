# Mindstitch plugin for Claude Code

Learn what your AI coding agent just built. While Claude Code works, this plugin sends the lines
it changed (with secrets removed) to your Mindstitch server. The server spots concepts that are
new to you and turns them into short cards: what the concept is, and why it's in your code.

Cards are made on the server after each turn, so they never slow Claude Code down.

> Status: early (0.1.0). The server side of cards comes next; today the plugin signs in and
> sends each turn, and shows cards once the server provides them.

## Install

```
/plugin install mindstitch --marketplace MindStitch/claude-plugin
```

Then sign in:

```
/mindstitch:login
```

Requirements: Claude Code, Python 3.10 or newer (standard library only, nothing to install),
and on Windows, Git for Windows (Claude Code runs the hooks with its Git Bash).

## What it does

| When | What the plugin does | Network |
|---|---|---|
| Session start | Says (once) if you were signed out, if the plugin needs an update, or if cards are waiting. Checks the sign-in with a 0.4 s limit, then starts a background run that sends anything queued. | `GET /api/v1/device/me` |
| After each Edit, Write or MultiEdit | Works out the changed lines, removes secrets, and saves them on this computer. | None |
| End of each turn | Puts the turn in a local queue and starts a background process that sends it. The hook returns at once and never waits for the server. | `POST /api/v1/ingest`, in the background |

Every hook finishes in well under a second, never shows an error to you or to Claude, and adds
nothing to Claude's context. Problems go to a quiet log: `~/.mindstitch/logs/mindstitch.log`.

## Exactly what leaves your computer

One request per agent turn, to your Mindstitch server only, with:

- **Changed lines plus up to 10 lines of context around them**, for each file the agent edited,
  in unified-diff form. Never whole files: a one-line change to a 300-line file sends 22
  lines. A new file is all changed lines, so up to its first 1,000 lines are sent.
- **The file's path relative to the project root** (for example `src/auth/tokens.py`), its
  language, and which tool made the change.
- **The project's folder name** (for example `my-app`), never its full path.
- **The Claude Code session id**, the time of the turn, and how many secrets were removed.
- Headers: your device token, the plugin version (`X-Mindstitch-Client: claude-plugin/0.1.0`)
  and a random id for the turn (so a resend is never counted twice).

**Secrets are removed before anything is saved or sent**: API keys (AWS, Anthropic, OpenAI,
GitHub, Stripe, Slack, Google), Mindstitch tokens, private keys, JWTs, passwords in URLs and
connection strings, values assigned to names like `password` or `api_key`, and long random-
looking strings. They become `[REDACTED:<kind>]`. The server runs the same rules again.

**Not sent unless you turn it on:** the agent's final message for the turn (what Claude said it
did). It is off by default because nothing on the server uses it yet; card-making will. Turned
on, it is sent with secrets removed, up to 4,000 characters (see "Turning parts off and on").

**Never sent at all:**

- files matched by your `.gitignore` files (and `.git/info/exclude`);
- files matched by `.mindstitchignore` files (same syntax as `.gitignore`, in the project root or
  any folder);
- secrets and noise, whatever your ignore files say: `.env` and `.env.*`, `*.pem`, `*.key`,
  `id_rsa` and similar keys, `secrets.*`, `credentials.*`, `.npmrc`, `.netrc`, Terraform state,
  lock files (`package-lock.json`, `*.lock`, `go.sum`, ...), minified files, images, archives
  and other binaries;
- files larger than 200 KB;
- files outside the project (the git repository Claude Code was started in, or that folder).

A `!pattern` in `.mindstitchignore` can't bring back a file that `.gitignore` or the built-in
list excludes.

### Turning parts off and on

| To... | Do this |
|---|---|
| Stop for this session | `/mindstitch:pause` (resume: `/mindstitch:resume`) |
| Stop for this project, in every session | `/mindstitch:pause project` (resume: `/mindstitch:resume project`) |
| Skip some files | List them in `.mindstitchignore` |
| Send the agent's final message (off by default) | Set `"send_agent_message": true` in `~/.mindstitch/config.json`, or the environment variable `MINDSTITCH_SEND_AGENT_MESSAGE=1` (the variable wins over the file; `0` turns it off again) |
| Stop everything | Environment variable `MINDSTITCH_DISABLED=1`, or disable the plugin in `/plugin` |
| Sign out and delete the token | `/mindstitch:logout` |

`/mindstitch:status` shows what is being sent right now.

## Commands

| Command | What it does |
|---|---|
| `/mindstitch:login [--server URL]` | Signs this computer in. Shows a code, opens your browser at the server's sign-in page; you check the code, pick the organization and approve. `--server` points at another server (saved for next time); the default is `http://127.0.0.1:8000` for now. |
| `/mindstitch:logout` | Revokes this device's token on the server and deletes it here, with any unsent turns. |
| `/mindstitch:status` | Who you're signed in as, in which organization; whether sending is on; whether the agent's final message is sent; the offline queue. |
| `/mindstitch:pause [project]` | Stops collecting for this session, or for this project until resumed. |
| `/mindstitch:resume [project]` | Starts again. |
| `/mindstitch:doctor` | Checks Python, the data folder, the server, the sign-in, the plugin version and the hooks, shows whether the agent's final message is sent, and says how to fix what's wrong. |

The commands run a small script and show its output; Claude only relays it.

## Offline

If the server can't be reached, turns wait in `~/.mindstitch/outbox` (at most 500 turns or 7
days, oldest dropped first) and are sent after a later turn or session start, each with its
original id, so nothing is counted twice. If the server rate-limits the plugin, it waits as long
as the server asks.

## Your data on this computer

Everything is in `~/.mindstitch` (`%USERPROFILE%\.mindstitch` on Windows):

| Path | What |
|---|---|
| `credentials.json` | Your device token. On macOS and Linux readable only by you (0600); on Windows in your profile folder. |
| `config.json` | Settings: `server`, `send_agent_message` |
| `sessions/`, `outbox/` | Collected changes and queued turns (secrets already removed) |
| `logs/mindstitch.log` | Quiet log: counts, paths and status codes, never code or tokens |
| `python` | The Python the plugin found (delete it to search again) |

## Troubleshooting

Run `/mindstitch:doctor` first. It prints one line per check, and a fix for each problem:

```
Mindstitch doctor (plugin 0.1.0)

OK    Python 3.13.1 (/usr/bin/python3)
OK    Data folder /home/you/.mindstitch is writable
FAIL  Server https://mindstitch.example.com can't be reached (timed out)
      → Check that the server is running and the address is right (...)
...
```

Common cases:

- **"Hooks have never run"**: check that the plugin is enabled in `/plugin`, then restart
  Claude Code. On Windows, install Git for Windows: Claude Code runs hooks with its Git Bash.
- **"needs Python 3.10 or newer"**: install it from python.org (on Windows, tick "Add
  python.exe to PATH"), or set `MINDSTITCH_PYTHON` to its full path, then restart Claude Code.
- **Signed out**: the device was revoked on the website's Devices page, or unused for 90 days.
  Run `/mindstitch:login`.
- **"no longer supported"**: update the plugin from `/plugin`, then restart Claude Code.
- **Nothing shows up on the server**: `/mindstitch:status` shows the offline queue and when a
  turn was last sent; the log is in `~/.mindstitch/logs/`.

## Development

Load the plugin from a checkout, without installing it:

```bash
git clone https://github.com/MindStitch/claude-plugin.git
claude --plugin-dir ./claude-plugin
```

After editing files, run `/reload-plugins` in the session. `claude plugin validate .` checks the
manifest.

Tests and checks (development only; [uv](https://docs.astral.sh/uv/) installs pytest, ruff and
mypy):

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Layout:

```
.claude-plugin/plugin.json     manifest; marketplace.json makes this repo a marketplace
hooks/hooks.json               SessionStart, PostToolUse (Edit|Write|MultiEdit), Stop
commands/*.md                  /mindstitch:* commands
scripts/run.sh                 finds Python, runs the plugin, always exits 0
scripts/mindstitch/            the plugin (standard library only)
tests/                         pytest; a fake server; the launcher run end to end
```

### Redaction is shared with the server

`scripts/mindstitch/redaction.py` is the source of truth for the redaction rules. The platform
keeps a byte-for-byte copy at `mindstitch/ingest/redaction.py`, and its `tests/test_redaction.py`
is this repository's `tests/test_redaction.py` except for the import line. The platform's CI
fetches both files from this repository's `main` (public, no token needed) and fails if its
copies differ.

To change redaction, always in this order:

1. Change `scripts/mindstitch/redaction.py` and `tests/test_redaction.py` here, and merge to
   `main`.
2. Copy both into the platform, byte for byte, and open a platform pull request. From the
   platform checkout (taking the files from git keeps LF line endings on Windows):

   ```bash
   git -C ../claude-plugin fetch origin
   git -C ../claude-plugin show origin/main:scripts/mindstitch/redaction.py > mindstitch/ingest/redaction.py
   git -C ../claude-plugin show origin/main:tests/test_redaction.py \
     | sed 's/^from mindstitch.redaction import /from mindstitch.ingest.redaction import /' \
     > tests/test_redaction.py
   ```

Between the two steps the platform's CI fails on every pull request and push to `main`: that is
the reminder to finish step 2.

## License

MIT
