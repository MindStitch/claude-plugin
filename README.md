# Mindstitch plugin for Claude Code

Learn what your AI coding agent just built. After each Claude Code turn, this plugin sends the
lines that changed in your project (with secrets removed) to your Mindstitch server. The server spots concepts that are
new to you and turns them into short cards: what the concept is, and why it's in your code.

Cards are made on the server after each turn, so they never slow Claude Code down.

> **Status: early (0.1.0).** There's no public server for it yet. By default the plugin looks for a
> Mindstitch server on your own computer (`http://127.0.0.1:8000`), so you can read the code and run
> the tests, but not get cards yet.

**Website:** https://www.mindstitch.dev

## In short

- After each turn, it finds the lines that changed, also when they were changed through scripts
- It removes secrets, such as API keys and passwords, before anything is saved or sent
- If the server can't be reached, it keeps the turns and sends them later, without counting one twice
- You can pause it for a session or for a project

## What I built

[Alban Rrahmani](https://github.com/albanrr21) wrote this plugin: finding the changes, removing
secrets, the offline queue, the sign-in, the commands and the tests. It grew out of LearnLoop, a team
project at the 2026 Genpact hackathon.

## Install

```
/plugin install mindstitch --marketplace MindStitch/claude-plugin
```

Then sign in (needs a Mindstitch server):

```
/mindstitch:login
```

Requirements: Claude Code, Python 3.10 or newer (standard library only, nothing to install),
and git (on Windows, Git for Windows: Claude Code runs the hooks with its Git Bash).

Everything below is the detailed guide.

## What it does

| When | What the plugin does | Network |
|---|---|---|
| Session start | Says (once) if you were signed out, if the plugin needs an update, or if cards are waiting. Checks the sign-in with a 0.4 s limit, then starts a background run that sends anything queued. | `GET /api/v1/device/me` |
| You submit a prompt | In a git repository, notes what the project looks like now (see "How changes are found"). | None |
| After each Edit, Write or MultiEdit | Works out the changed lines, removes secrets, and saves them on this computer. Used outside git, and to tell which tool changed a file. | None |
| End of each turn | Works out what changed in the project during the turn, one diff per file, puts the turn in a local queue and starts a background process that sends it. Never waits for the server. | `POST /api/v1/ingest`, in the background |

Every hook finishes in under a second, never shows an error to you or to Claude, and adds
nothing to Claude's context. Problems go to a quiet log: `~/.mindstitch/logs/mindstitch.log`.

## How changes are found

**In a git repository**, everything that changed in the project during a turn is collected, however
it changed: the Edit and Write tools, scripts and commands the agent ran through Bash (`sed`,
`python -c`, code generators, formatters, `git checkout`), and files created or deleted. A file
changed several times in a turn is sent once, as one diff from the start of the turn to its end.

- When you submit a prompt, the plugin asks git which files differ from its index (`git status`)
  and keeps a redacted copy of those few files. Every other file is exactly what git already
  stores, so nothing else is copied.
- When the turn ends, it asks again, and diffs each file that changed against how it was at the
  prompt.
- It only reads your repository: no `git add`, no commits, no stash; your index, branches, stash
  and files are never changed. Git LFS filters and git's file-system monitor are not started.
- It must fit in the hooks' one-second limit. If git is too slow (very large repositories,
  especially on Windows; see "Speed" below), or the project isn't a git repository, the plugin
  collects only the Edit, Write and MultiEdit calls, as `/mindstitch:status` shows.

**Outside git**, only Edit, Write and MultiEdit calls are collected; changes made through Bash
are missed.

### Speed

Each hook must finish within a second, and starting the hook (Git Bash, then Python) already
takes about 0.4 s on Windows. Measured on a Windows 11 laptop where starting any program takes
0.1–0.17 s, with `tests/bench_snapshot.py` (the agent changes 3 files, adds one and deletes one):

| Repository | Files | Prompt hook | End-of-turn hook | Collected |
|---|---|---|---|---|
| Small project (the tests' repository) | 4 | 0.50 s | 0.53 s | Whole turn |
| Django | 7,100 | 0.75 s | 0.83 s | Whole turn on most turns; Edit/Write only when the turn's files take too long to read |
| VS Code | 22,600 | 0.78 s | 0.85 s | Edit/Write only: `git status` doesn't fit at the end of the turn |
| Linux kernel | 97,400 | 0.88 s | 0.44 s | Edit/Write only: `git status` doesn't fit at the prompt |

Most of the time is `git status` checking every file's size and time (0.27 s for VS Code) and
removing secrets from the changed files (about 1.5 MB/s). After git is too slow twice in a row
the plugin stops trying in that project for a day, so those hooks take about 0.4 s again. Not yet
measured on macOS and Linux, where starting programs is much cheaper.

## Exactly what leaves your computer

One request per agent turn, to your Mindstitch server only, with:

- **Changed lines plus up to 10 lines of context around them**, for each file that changed
  during the turn, in unified-diff form. Never whole files: a one-line change to a 300-line file
  sends 22 lines. A new file is all changed lines, so up to its first 1,000 lines are sent; a
  deleted file, its removed lines, also up to 1,000.
- **The file's path relative to the project root** (for example `src/auth/tokens.py`), its
  language, and which tool made the change (`Edit`, `Write`, `MultiEdit`, or `Bash` for a file
  no Edit/Write call touched).
- **Changes you or other programs make during the turn are included.** In a git repository the
  plugin compares the project at the prompt with the project at the end of the turn, so edits
  you save in your editor while Claude works, a formatter that runs on save, or a build that
  rewrites a tracked file are sent along with the agent's changes (with the same rules: ignore
  files, size, secrets). Pause with `/mindstitch:pause` while you work on something private.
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
- files outside the project (the git repository Claude Code was started in, or that folder),
  including through symbolic links, and files in git submodules.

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
| `/mindstitch:status` | Who you're signed in as, in which organization; whether sending is on; how changes are collected in this project (whole turn, or Edit/Write only and why); whether the agent's final message is sent; the offline queue. |
| `/mindstitch:pause [project]` | Stops collecting for this session, or for this project until resumed. |
| `/mindstitch:resume [project]` | Starts again. |
| `/mindstitch:doctor` | Checks Python, git, the data folder, the server, the sign-in, the plugin version and the hooks, shows how changes are collected and whether the agent's final message is sent, and says how to fix what's wrong. |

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
| `turns/` | For the turn in progress: a copy of git's index file (paths and content ids, no code) and the redacted text of files that differed from it at the prompt. Deleted when the turn ends |
| `snapshots/` | Per project: the redacted text of files that differ from git's index, so the next prompt only re-reads what changed (secrets already removed) |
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
- **Changes made through Bash aren't sent**: `/mindstitch:status` says whether the whole turn is
  collected in this project. Outside git, without git installed, or in a repository too large to
  check within the hooks' time limit, only Edit, Write and MultiEdit calls are. After git was too
  slow twice in a row, the plugin tries again the next day.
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
hooks/hooks.json               SessionStart, UserPromptSubmit, PostToolUse (Edit|Write|MultiEdit), Stop
commands/*.md                  /mindstitch:* commands
scripts/run.sh                 finds Python, runs the plugin, always exits 0
scripts/mindstitch/            the plugin (standard library only)
tests/                         pytest; a fake server; the launcher run end to end
tests/bench_snapshot.py        times the whole-turn snapshot on a repository you choose
```

`scripts/mindstitch/snapshot.py` is the whole-turn capture; its docstring explains how it stays
read-only. To time it on a large repository (use a scratch clone: it changes files and puts them
back):

```bash
uv run python tests/bench_snapshot.py ../some-large-clone 5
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
