"""The ``/mindstitch:*`` commands. Each prints plain text for the user and exits 0 (a non-zero
exit would abort the slash command and hide the message).

    login [--server URL]   start device sign-in: show the code, open the browser, poll in background
    login-wait             wait (up to 9 minutes) for the sign-in started by ``login``
    logout                 revoke this device's token on the server and delete it here
    status                 who you're signed in as, what is sent, the offline queue
    pause [project]        stop collecting for this session (or this project, until resumed)
    resume [project]       start again
    doctor                 check everything and say how to fix what's wrong
"""

from __future__ import annotations

import os
import platform
import sys
import time
import uuid
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mindstitch import (
    CLIENT_NAME,
    VERSION,
    account,
    api,
    credentials,
    outbox,
    pause,
    project,
    settings,
    snapshot,
    spawn,
    store,
    turns,
)
from mindstitch.credentials import Credentials
from mindstitch.log import error, log

DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
LOGIN_WAIT_SECONDS = 540  # under the Bash tool's 10-minute maximum


def _option(args: list[str], name: str) -> str | None:
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


def _ago(ts: Any) -> str:
    if not isinstance(ts, (int, float)):
        return "never"
    seconds = max(0, int(time.time() - ts))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"


def _session_id(args: list[str]) -> str:
    return (_option(args, "--session") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()


def _current_root() -> Path:
    return project.find_root(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def _unreachable(server: str) -> str:
    return (
        f"Can't reach the Mindstitch server at {server}.\n"
        "- Is the server running, and is this computer online?\n"
        "- Wrong address? Sign in with /mindstitch:login --server https://your-server"
    )


# --- login ------------------------------------------------------------------------------------


def _login_path() -> Path:
    return store.home() / "login.json"


def device_name() -> str:
    return f"Claude Code on {platform.node() or 'this computer'}"[:100]


def _open_browser(url: str) -> bool:
    if os.environ.get("MINDSTITCH_NO_BROWSER"):
        return False
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def login(args: list[str]) -> str:
    creds = credentials.load()
    if creds is not None:
        return (
            f"Already signed in as {creds.email} ({creds.org_name}) on {creds.server}.\n"
            "To sign in again or switch organization, run /mindstitch:logout first."
        )
    server_arg = _option(args, "--server")
    server = settings.normalize_server(server_arg) if server_arg else settings.default_server()
    problem = settings.server_problem(server)
    if problem:
        return problem
    try:
        resp = api.call(
            "POST",
            server,
            "/api/v1/device/code",
            form={"client_id": CLIENT_NAME, "device_name": device_name()},
            timeout=10,
        )
    except api.Offline:
        return _unreachable(server)
    if resp.status == 426:
        return account.update_message({"min_version": resp.data.get("min_version")})
    if resp.status == 429:
        return f"Too many sign-in attempts. Try again in {resp.retry_after():.0f} seconds."
    data = resp.data
    needed = ("device_code", "user_code", "verification_uri", "expires_in", "interval")
    if resp.status != 200 or not all(k in data for k in needed):
        return (
            f"The server at {server} couldn't start a sign-in (HTTP {resp.status}). {resp.detail}"
        )
    if server_arg:
        settings.save_config(server=server)
    login_id = uuid.uuid4().hex
    url = str(data.get("verification_uri_complete") or data["verification_uri"])
    store.write_json(
        _login_path(),
        {
            "id": login_id,
            "server": server,
            "device_code": data["device_code"],
            "interval": int(data["interval"]),
            "expires_at": time.time() + int(data["expires_in"]),
        },
        private=True,
    )
    store.set_state("login", {"id": login_id, "status": "pending", "user_code": data["user_code"]})
    spawn.spawn("login-poll")
    opened = _open_browser(url)
    minutes = int(data["expires_in"]) // 60
    return "\n".join(
        [
            "Mindstitch sign-in",
            "",
            f"  Code: {data['user_code']}",
            f"  Page: {url}",
            "",
            ("Your browser should now show that page. " if opened else "Open that page. ")
            + "Check that it shows the same code, choose the organization, and approve.",
            f"The code expires in {minutes} minutes.",
        ]
    )


def _finish_login(login_id: str, status: str, message: str) -> None:
    current = store.get_state("login")
    if isinstance(current, dict) and current.get("id") == login_id:
        store.set_state("login", {**current, "status": status, "message": message})
    pending = store.read_json(_login_path())
    if isinstance(pending, dict) and pending.get("id") == login_id:
        store.remove(_login_path())
    log(f"login: {status}")


def login_poll(sleep: Callable[[float], None] = time.sleep) -> None:
    """Background: poll ``/device/token`` at the server's interval (RFC 8628)."""
    pending = store.read_json(_login_path())
    if not isinstance(pending, dict):
        return
    login_id = str(pending["id"])
    server = str(pending["server"])
    interval = max(1.0, float(pending.get("interval") or 5))
    expires_at = float(pending["expires_at"])
    while time.time() < expires_at:
        sleep(interval)
        current = store.read_json(_login_path())
        if not isinstance(current, dict) or current.get("id") != login_id:
            return  # cancelled, or replaced by a newer login
        try:
            resp = api.call(
                "POST",
                server,
                "/api/v1/device/token",
                form={
                    "grant_type": DEVICE_CODE_GRANT,
                    "device_code": str(pending["device_code"]),
                    "client_id": CLIENT_NAME,
                },
                timeout=15,
            )
        except api.Offline:
            continue
        if resp.status == 200:
            user = resp.data.get("user") or {}
            org = resp.data.get("org") or {}
            creds = Credentials(
                server=server,
                token=str(resp.data.get("access_token") or ""),
                email=str(user.get("email") or "") if isinstance(user, dict) else "",
                org=org if isinstance(org, dict) else {},
            )
            try:
                credentials.save(creds)
            except (ValueError, OSError) as exc:
                error(f"login: could not save the token: {exc!r}")
                _finish_login(login_id, "failed", f"Couldn't save the token: {exc}")
                return
            store.set_state("signed_out", None)
            store.set_state("update_required", None)
            _finish_login(
                login_id,
                "done",
                f"Signed in as {creds.email} in organization {creds.org_name} ({server}).",
            )
            return
        if resp.status == 400:
            code = str(resp.data.get("error") or "")
            if code == "authorization_pending":
                continue
            if code == "slow_down":
                new = resp.data.get("interval")
                interval = float(new) if isinstance(new, int) else interval + 5
                continue
            if code == "expired_token":
                _finish_login(login_id, "expired", "The code expired before it was approved.")
            elif code == "access_denied":
                _finish_login(login_id, "denied", "The sign-in was denied in the browser.")
            else:
                desc = resp.data.get("error_description") or code
                _finish_login(login_id, "failed", f"The sign-in failed: {desc}")
            return
        if resp.status == 429:
            sleep(resp.retry_after())
            continue
        if resp.status == 426:
            _finish_login(login_id, "failed", account.update_message(resp.data))
            return
        # 5xx and others: keep trying until the code expires.
    _finish_login(login_id, "expired", "The code expired before it was approved.")


def login_wait(args: list[str], sleep: Callable[[float], None] = time.sleep) -> str:
    timeout = float(_option(args, "--timeout") or LOGIN_WAIT_SECONDS)
    end = time.time() + timeout
    while True:
        state = store.get_state("login")
        if not isinstance(state, dict):
            return "No sign-in in progress. Run /mindstitch:login."
        status = state.get("status")
        message = str(state.get("message") or "")
        if status == "done":
            return (
                message + "\nFrom now on, the lines the agent changes (secrets removed) are "
                "sent after each turn. /mindstitch:status shows what is sent."
            )
        if status in {"denied", "expired", "failed"}:
            return message + "\nRun /mindstitch:login to try again."
        if time.time() >= end:
            return (
                f"Still waiting for approval of code {state.get('user_code')}. Approve it in the "
                "browser; the sign-in completes on its own. /mindstitch:status shows when it has."
            )
        sleep(1.0)


# --- logout -----------------------------------------------------------------------------------


def logout(args: list[str]) -> str:
    store.remove(_login_path())
    creds = credentials.load()
    if creds is None:
        return "You're not signed in."
    try:
        resp = api.call("POST", creds.server, "/api/v1/device/revoke", token=creds.token)
        if resp.status in {200, 204}:
            server_note = "The token was revoked on the server"
        elif resp.status == 401:
            server_note = "The server had already revoked or expired the token"
        else:
            server_note = (
                f"The server answered HTTP {resp.status}, so revoke this device on the "
                "website's Devices page to be sure"
            )
    except api.Offline:
        server_note = (
            "The server couldn't be reached, so revoke this device on the website's Devices page"
        )
    credentials.delete()
    dropped = outbox.clear()
    turns.clear_sessions()
    for key in ("signed_out", "me", "login", "update_required"):
        store.set_state(key, None)
    log("logout")
    lines = [f"Signed out of {creds.server}. {server_note}; it is deleted from this computer."]
    if dropped:
        lines.append(f"{dropped} unsent turn(s) were deleted.")
    return "\n".join(lines)


# --- status -----------------------------------------------------------------------------------


def _sending_line(session_id: str, root: Path) -> str:
    if settings.disabled():
        return "Sending: off (MINDSTITCH_DISABLED is set)"
    if session_id and pause.session_paused(session_id):
        return "Sending: paused for this session (/mindstitch:resume)"
    if pause.project_paused(root):
        return f"Sending: paused for project {root.name} (/mindstitch:resume project)"
    return f"Sending: on, for project {root.name}"


def _capture_line(root: Path) -> str:
    reason = snapshot.unavailable_reason(root)
    if reason is None:
        return (
            "Changes collected: everything that changes in the project during a turn (Edit, "
            "Write, Bash scripts, formatters, your own edits), one diff per file"
        )
    return (
        f"Changes collected: Edit, Write and MultiEdit calls only ({reason}); changes made "
        "through Bash are missed"
    )


def _git_version() -> str | None:
    import subprocess

    try:
        out = subprocess.run(
            ["git", "--version"],  # noqa: S607 (git from PATH, as the hooks use it)
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.decode("utf-8", "replace").strip()


def _agent_message_line() -> str:
    if settings.send_agent_message():
        return "Agent's final message: sent, secrets removed"
    return (
        "Agent's final message: not sent (the default; to send it, set "
        f'"send_agent_message": true in {settings.config_path()} '
        "or MINDSTITCH_SEND_AGENT_MESSAGE=1)"
    )


def status(args: list[str]) -> str:
    lines = [f"Mindstitch plugin {VERSION}"]
    creds = credentials.load()
    if creds is None:
        gone = account.signed_out()
        if gone:
            lines.append(
                f"Signed out: {gone.get('reason')}. Run /mindstitch:login to sign in again."
            )
            account.mark_announced()
        else:
            lines.append("Not signed in. Run /mindstitch:login.")
        login_state = store.get_state("login")
        if isinstance(login_state, dict) and login_state.get("status") == "pending":
            lines.append(
                f"A sign-in is waiting for approval (code {login_state.get('user_code')})."
            )
        return "\n".join(lines)

    lines.append(f"Server: {creds.server}")
    try:
        resp = api.call("GET", creds.server, "/api/v1/device/me", token=creds.token, timeout=5)
    except api.Offline:
        lines.append(
            f"Signed in as {creds.email} ({creds.org_name}), but the server can't be reached "
            "right now. Turns are kept on this computer and sent when it's back."
        )
    else:
        account.apply_device_me(creds.token_id, resp)
        if resp.status == 200:
            me = store.get_state("me") or {}
            lines.append(
                f"Signed in as {me.get('email')} in {me.get('org')} (role: {me.get('role')})"
            )
            lines.append(f"Device: {me.get('device')} (token …{me.get('token_hint')})")
            update = account.update_required()
            lines.append(account.update_message(update) if update else "Plugin version: supported")
        elif resp.status == 401:
            lines.append(
                "Signed out: this device was revoked or has expired. "
                "Run /mindstitch:login to sign in again."
            )
            account.mark_announced()
            return "\n".join(lines)
        elif resp.status == 426:
            update = account.update_required() or {}
            lines.append(account.update_message(update))
        else:
            lines.append(f"The server answered HTTP {resp.status}. {resp.detail}")

    lines.append(_sending_line(_session_id(args), _current_root()))
    lines.append(_capture_line(_current_root()))
    lines.append(_agent_message_line())
    waiting = outbox.count()
    offline = store.get_state("offline")
    queue = f"Offline queue: {waiting} turn(s) waiting"
    if waiting and isinstance(offline, dict):
        queue += f" (server unreachable since {_ago(offline.get('since'))})"
    lines.append(queue)
    last = store.get_state("last_sent")
    lines.append(f"Last turn sent: {_ago(last.get('at') if isinstance(last, dict) else None)}")
    if waiting:
        spawn.spawn("sender")
    return "\n".join(lines)


# --- pause / resume ---------------------------------------------------------------------------


def _wants_project(args: list[str]) -> bool:
    return any(a.lstrip("-").lower() == "project" for a in args)


def pause_cmd(args: list[str]) -> str:
    root = _current_root()
    if _wants_project(args):
        pause.pause_project(root)
        return (
            f"Paused for project {root.name}: nothing from it is collected or sent, in any "
            "session, until /mindstitch:resume project."
        )
    session_id = _session_id(args)
    if not session_id:
        return "Couldn't tell which session this is. Use /mindstitch:pause project instead."
    pause.pause_session(session_id)
    turns.discard(session_id)
    return (
        "Paused for this session: changes aren't collected or sent until /mindstitch:resume "
        "(or a new session)."
    )


def resume_cmd(args: list[str]) -> str:
    root = _current_root()
    if _wants_project(args):
        was = pause.resume_project(root)
        return f"Resumed for project {root.name}." if was else f"{root.name} wasn't paused."
    session_id = _session_id(args)
    was = bool(session_id) and pause.resume_session(session_id)
    message = "Resumed for this session." if was else "This session wasn't paused."
    if pause.project_paused(root):
        message += f" Project {root.name} is still paused: /mindstitch:resume project."
    return message


# --- doctor -----------------------------------------------------------------------------------


def doctor(args: list[str]) -> str:
    checks: list[tuple[str, str, str]] = []  # (OK|WARN|FAIL, what, fix)

    def add(level: str, what: str, fix: str = "") -> None:
        checks.append((level, what, fix))

    py = sys.version_info
    add(
        "OK" if py >= (3, 10) else "FAIL",
        f"Python {py.major}.{py.minor}.{py.micro} ({sys.executable})",
        "" if py >= (3, 10) else "Install Python 3.10 or newer from python.org.",
    )
    try:
        store.ensure_dir(store.home())
        probe = store.home() / f".doctor-{uuid.uuid4().hex}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("OK", f"Data folder {store.home()} is writable")
    except OSError as exc:
        add("FAIL", f"Can't write to {store.home()}: {exc}", "Check the folder's permissions.")

    creds = credentials.load()
    server = creds.server if creds else settings.default_server()
    try:
        health = api.call("GET", server, "/api/v1/health", timeout=5)
        if health.status == 200:
            add("OK", f"Server {server} is reachable")
        else:
            add("FAIL", f"Server {server} answered HTTP {health.status}", "Check the server URL.")
    except api.Offline as exc:
        add(
            "FAIL",
            f"Server {server} can't be reached ({exc})",
            "Check that the server is running and the address is right "
            "(/mindstitch:logout, then /mindstitch:login --server <url>).",
        )

    if creds is None:
        gone = account.signed_out()
        add(
            "FAIL",
            "Not signed in" + (f" ({gone.get('reason')})" if gone else ""),
            "Run /mindstitch:login.",
        )
    else:
        perm = credentials.permission_problem()
        if perm:
            add("WARN", "Token file permissions", perm)
        try:
            resp = api.call("GET", creds.server, "/api/v1/device/me", token=creds.token, timeout=5)
            account.apply_device_me(creds.token_id, resp)
            if resp.status == 200:
                me = store.get_state("me") or {}
                add("OK", f"Signed in as {me.get('email')} in {me.get('org')}")
                update = account.update_required()
                if update:
                    add(
                        "FAIL",
                        f"Plugin {VERSION} is no longer supported",
                        account.update_message(update),
                    )
                else:
                    add("OK", f"Plugin {VERSION} is supported by the server")
            elif resp.status == 401:
                add(
                    "FAIL",
                    "The server no longer accepts this device's token",
                    "Run /mindstitch:login.",
                )
            elif resp.status == 426:
                add(
                    "FAIL",
                    f"Plugin {VERSION} is too old for the server",
                    "Update the plugin from /plugin.",
                )
            else:
                add("WARN", f"Sign-in check answered HTTP {resp.status}", resp.detail)
        except api.Offline:
            add("WARN", "Couldn't check the sign-in (server unreachable)")

    session_start = store.get_state("hook-SessionStart")
    if not isinstance(session_start, dict):
        add(
            "FAIL",
            "Hooks have never run",
            "Check that the plugin is enabled (/plugin → Installed) and restart Claude Code. "
            "On Windows, hooks need Git for Windows (Git Bash).",
        )
    else:
        stop_hook = store.get_state("hook-Stop")
        edit_hook = store.get_state("hook-PostToolUse")
        add(
            "OK",
            "Hooks are running (last session start "
            f"{_ago(session_start.get('at'))}, last edit "
            f"{_ago(edit_hook.get('at') if isinstance(edit_hook, dict) else None)}, last turn end "
            f"{_ago(stop_hook.get('at') if isinstance(stop_hook, dict) else None)})",
        )

    session_id = _session_id(args)
    root = _current_root()
    sending = _sending_line(session_id, root)
    add("OK" if sending.startswith("Sending: on") else "WARN", sending)
    git = _git_version()
    capture = _capture_line(root)
    if git is None:
        add(
            "WARN",
            "git not found: only Edit, Write and MultiEdit changes are collected",
            "Install git (on Windows, Git for Windows) so changes made through Bash are "
            "collected too.",
        )
    elif snapshot.unavailable_reason(root) is None:
        add("OK", capture)
    else:
        add(
            "WARN",
            capture,
            "Expected outside git and in very large repositories; nothing to fix. Inside a "
            "git repository, retried automatically the next day.",
        )
    add("OK", _agent_message_line())
    waiting = outbox.count()
    if waiting:
        add(
            "WARN",
            f"{waiting} turn(s) waiting in the offline queue",
            "They are sent automatically when the server is reachable.",
        )
        if creds is not None:
            spawn.spawn("sender")
    errors = _recent_errors()
    if errors:
        add(
            "WARN",
            f"{errors} error(s) in the log in the last 24 h",
            f"See {store.home() / 'logs' / 'mindstitch.log'}",
        )

    width = max(len(level) for level, _, _ in checks)
    out = [f"Mindstitch doctor (plugin {VERSION})", ""]
    for level, what, fix in checks:
        out.append(f"{level.ljust(width)}  {what}")
        if fix and level != "OK":
            out.append(f"{' ' * width}  → {fix}")
    problems = sum(1 for level, _, _ in checks if level == "FAIL")
    out += ["", "Everything looks fine." if not problems else f"{problems} problem(s) found."]
    return "\n".join(out)


def _recent_errors() -> int:
    path = store.home() / "logs" / "mindstitch.log"
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 86400))
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return sum(1 for line in fh if " ERROR " in line and line[:19] >= cutoff)
    except OSError:
        return 0


COMMANDS: dict[str, Callable[[list[str]], str]] = {
    "login": login,
    "login-wait": login_wait,
    "logout": logout,
    "status": status,
    "pause": pause_cmd,
    "resume": resume_cmd,
    "doctor": doctor,
}


def main(args: list[str]) -> str:
    if not args or args[0] not in COMMANDS:
        return "Usage: " + ", ".join(sorted(COMMANDS))
    return COMMANDS[args[0]](args[1:])
