"""Whole-turn capture: the project when the prompt was submitted against the project when the
turn ends, one diff per file per turn, whatever made the change (Edit, Write, a script the agent
ran through Bash, a formatter, or you in your editor during the turn).

Git work trees only, and read-only on the repository:

- UserPromptSubmit (``begin``): copy the repository's index file (paths and blob ids, no file
  contents) and list the files that differ from it with ``git status``: tracked files changed
  or gone, and untracked files that aren't ignored. Those few files are read, checked (ignore
  rules, binary, 200 KB), redacted, and kept in ``~/.mindstitch/turns/<session>/``. Every other
  file is exactly its blob in the copied index, already in the repository's object store.
- Stop (``finish``): list again. Candidates are the files that differed before or differ now,
  plus files whose index entry changed during the turn (the agent staged, committed, stashed or
  switched branch). For each, the old text is the redacted copy or the index blob
  (``git cat-file``), the new text is the file now; both are redacted, then diffed with 10 lines
  of context.

Only ``status``, ``ls-files`` and ``cat-file`` run, with optional locks off (so ``status`` never
writes the index), and no file-system monitor, Git LFS filter or lazy fetch: the repository's
index, refs, stash, objects and working tree are never written. Nothing unredacted is stored.
Redacting is the slow part (about 1.5 MB/s), so the redacted text of files that differ from the
index is cached per project (``~/.mindstitch/snapshots/``) and only files whose size or time
changed are read again.

``finish`` returns None when there is no usable snapshot; the Edit/Write changes collected by
PostToolUse are then sent as before. That happens outside git, when git is missing or fails,
with a very large index or too many uncommitted files, and when the time budget runs out (if
git itself was too slow, snapshots are skipped for the project for a day).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from mindstitch import hunks, ignore, project, store
from mindstitch.log import log
from mindstitch.redaction import REDACTED, redact, redact_lines

# Every hook must finish within a second. Hooks pass a deadline counted from Python's start
# (``mindstitch.STARTED``): the launcher and Python's own start-up take up to 0.35 s before
# that on Windows, and Stop still has to seal the turn and start the sender afterwards.
BEGIN_UNTIL = 0.55  # seconds after Python started
FINISH_UNTIL = 0.5
# Without a deadline (tests, tools): seconds from the call.
BEGIN_BUDGET = 0.5
FINISH_BUDGET = 0.5
MAX_INDEX_BYTES = 32 * 1024 * 1024  # about 250,000 tracked files
MAX_DIRTY_FILES = 2000  # files differing from the index when the prompt is submitted
MAX_BASELINE_BYTES = 16 * 1024 * 1024  # their redacted text
MAX_CHANGES = 100  # files per turn, the server's limit
# A turn interrupted with Esc has no Stop: its snapshot is kept for the next prompt (so its
# changes are sent with the next turn) unless it is older than this.
MAX_BASELINE_AGE = 12 * 3600
ABANDONED_SECONDS = 24 * 3600  # snapshots of sessions that never came back are deleted
SLOW_BACKOFF = 24 * 3600
SLOW_STRIKES = 2  # git timeouts in a row before the backoff

_MARKER = REDACTED.split("{", 1)[0]  # "[REDACTED:"
_WINDOWS_NO_WINDOW = 0x08000000
# Environment variables that would point git at another repository or index.
_GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
)
# No side effects: no file-system monitor daemon to start, and no Git LFS filter (``status``
# would start ``git-lfs filter-process`` for changed LFS files, which writes into .git/lfs and
# .git/hooks; these are the overrides git-lfs itself uses for its own git calls).
_GIT_CONFIG = (
    "core.fsmonitor=false",
    "core.quotePath=false",
    "filter.lfs.process=",
    "filter.lfs.clean=",
    "filter.lfs.smudge=",
    "filter.lfs.required=false",
)


class Unavailable(Exception):
    """No snapshot for this turn; the message says why (for the log and ``status``)."""


class TimedOut(Unavailable):
    pass


class GitTimedOut(TimedOut):
    """git itself was too slow: the repository is too large for the budget on this computer."""


class Deadline:
    def __init__(self, seconds: float, until: float | None = None) -> None:
        """``until``: a ``time.monotonic()`` value; else ``seconds`` from now."""
        self.end = time.monotonic() + seconds if until is None else until

    def left(self) -> float:
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimedOut("took longer than the time budget")
        return left


# --- where things are ------------------------------------------------------------------------


def turn_dir(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")[:100]
    return store.home() / "turns" / safe


def git_dir(root: Path) -> Path | None:
    """The repository folder of the work tree ``root`` (``.git``, or where a ``.git`` file
    points, for linked worktrees and submodules)."""
    dot = root / ".git"
    try:
        if dot.is_dir():
            return dot
        if dot.is_file():
            text = dot.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                target = Path(text[len("gitdir:") :].strip())
                return target if target.is_absolute() else (root / target).resolve()
    except OSError:
        pass
    return None


def _slow_key(root: Path) -> str:
    return f"snapshot-slow-{project.key(root)}"


def _mark_slow(root: Path, reason: str) -> None:
    """git was too slow. Twice in a row (not a one-off hiccup), skip the project for a day."""
    state = store.get_state(_slow_key(root))
    count = int(state.get("count") or 0) + 1 if isinstance(state, dict) else 1
    until = time.time() + SLOW_BACKOFF if count >= SLOW_STRIKES else 0
    store.set_state(_slow_key(root), {"count": count, "until": until, "reason": reason})


def _not_slow(root: Path) -> None:
    if store.get_state(_slow_key(root)) is not None:
        store.set_state(_slow_key(root), None)


def unavailable_reason(root: Path) -> str | None:
    """Why whole-turn capture can't be used for ``root`` right now, or None. Cheap: no git."""
    gd = git_dir(root)
    if gd is None:
        return "not a git repository"
    slow = store.get_state(_slow_key(root))
    if isinstance(slow, dict) and float(slow.get("until") or 0) > time.time():
        return f"skipped for a day: {slow.get('reason')}"
    try:
        size = (gd / "index").stat().st_size
    except OSError:
        size = 0
    if size > MAX_INDEX_BYTES:
        return "the repository is very large"
    return None


# --- git ---------------------------------------------------------------------------------------


def stop(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.kill()
        with contextlib.suppress(Exception):
            proc.communicate(timeout=1)


class Git:
    """Read-only git commands on one work tree."""

    def __init__(self, root: Path, gd: Path) -> None:
        self.root = root
        self.git_dir = gd
        env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
        env.update(
            GIT_DIR=str(gd),
            GIT_WORK_TREE=str(root),
            GIT_OPTIONAL_LOCKS="0",
            GIT_NO_LAZY_FETCH="1",
            GIT_TERMINAL_PROMPT="0",
            LC_ALL="C",
        )
        self.env = env

    def start(self, args: list[str], index: Path | None) -> subprocess.Popen[bytes]:
        env = dict(self.env)
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        cmd = ["git"]
        for item in _GIT_CONFIG:
            cmd += ["-c", item]
        try:
            return subprocess.Popen(  # noqa: S603 (git with fixed arguments)
                [*cmd, *args],
                cwd=self.root,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_WINDOWS_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise Unavailable(f"git can't be started ({exc.__class__.__name__})") from exc

    def run_all(
        self,
        calls: list[tuple[list[str], Path | None, bytes | None]],
        deadline: Deadline,
    ) -> list[bytes]:
        """Run git commands at the same time (each process start costs ~50 ms on Windows) and
        return their outputs, in order. Raises Unavailable if one fails or time runs out."""
        procs = [self.start(args, index) for args, index, _ in calls]
        try:
            return [
                self.collect(proc, args[0], data, deadline)
                for proc, (args, _, data) in zip(procs, calls, strict=True)
            ]
        finally:
            for proc in procs:
                stop(proc)

    @staticmethod
    def collect(
        proc: subprocess.Popen[bytes], name: str, data: bytes | None, deadline: Deadline
    ) -> bytes:
        """Send ``data`` to a started command and return its output."""
        try:
            out, err = proc.communicate(data, timeout=deadline.left())
        except subprocess.TimeoutExpired as exc:
            raise GitTimedOut(f"git {name} took longer than the time budget") from exc
        if proc.returncode != 0:
            first = err.decode("utf-8", "replace").strip().splitlines()[:1]
            raise Unavailable(f"git {name} failed: {first[0] if first else '?'}")
        return out

    def differing(self, index: Path | None, deadline: Deadline) -> set[str]:
        """Files that differ from the index: tracked ones changed or gone, and untracked ones
        that aren't ignored. '/'-separated, relative to the root.

        One ``git status`` (Git for Windows' file-system cache makes it ~3 times faster than
        ``diff-files`` plus ``ls-files --others``). With optional locks off it never writes the
        index, not even to save refreshed file times."""
        [out] = self.run_all(
            [
                (
                    [
                        "status",
                        "--porcelain=v2",
                        "-z",
                        "--untracked-files=all",
                        "--ignore-submodules=all",
                        "--no-renames",
                    ],
                    index,
                    None,
                )
            ],
            deadline,
        )
        paths = set()
        records = iter(out.split(b"\0"))
        for record in records:
            kind = record[:2]
            raw = b""
            if kind == b"? ":
                raw = record[2:]
            elif kind in {b"1 ", b"2 ", b"u "}:
                fields = {b"1 ": 8, b"2 ": 9, b"u ": 10}[kind]
                parts = record.split(b" ", fields)
                # XY: X compares HEAD and the index, Y the index and the work tree.
                if len(parts) > fields and (kind == b"u " or parts[1][1:2] != b"."):
                    raw = parts[fields]
                if kind == b"2 ":
                    next(records, None)  # the original path of a rename
            if raw and not raw.endswith(b"/"):  # a folder: a nested repository
                paths.add(raw.decode("utf-8", "surrogateescape"))
        return paths

    def entries(self, indexes: list[Path | None], deadline: Deadline) -> list[dict[bytes, bytes]]:
        """For each index: ``path -> "mode id stage"`` for every entry."""
        outs = self.run_all(
            [(["ls-files", "-z", "--stage"], index, None) for index in indexes], deadline
        )
        found = []
        for out in outs:
            table: dict[bytes, bytes] = {}
            for record in out.split(b"\0"):
                meta, _, raw_path = record.partition(b"\t")
                if raw_path:
                    table[raw_path] = meta
            found.append(table)
        return found

    def indexed(
        self, paths: list[str], catfile: subprocess.Popen[bytes], deadline: Deadline
    ) -> dict[str, bytes | None]:
        """What an index holds for each path, read by ``catfile`` (``git cat-file --batch``
        started with that index): the blob's bytes, or None for something else (a submodule).
        A symlink's target is a blob too; the file on disk is then skipped. Paths not in the
        index are left out."""
        asked = [path for path in paths if "\n" not in path]
        data = "".join(f":{path}\n" for path in asked).encode("utf-8", "surrogateescape")
        out = self.collect(catfile, "cat-file", data, deadline)
        found: dict[str, bytes | None] = {}
        pos = 0
        for path in asked:
            end = out.find(b"\n", pos)
            if end == -1:
                break
            header = out[pos:end].split(b" ")
            pos = end + 1
            if len(header) != 3 or not header[2].isdigit() or len(header[0]) not in {40, 64}:
                continue  # "<name> missing": not in the index
            size = int(header[2])
            found[path] = out[pos : pos + size] if header[1] == b"blob" else None
            pos += size + 1
        return found


# --- files -------------------------------------------------------------------------------------


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").removeprefix("﻿")


def _read(root: Path, rel: str, known: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The file now: ``{"text", "size", "mtime_ns"}`` (redacted text), ``{"gone": True}``, or
    ``{"skip": reason, ...}``. ``known`` holds entries read earlier: one whose size and time
    still match is reused, since redacting is the slow part (about 1.5 MB/s)."""
    path = root / rel
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return {"gone": True}
    except OSError as exc:
        return {"skip": f"unreadable ({exc.__class__.__name__})"}
    earlier = known.get(rel)
    if earlier is not None and _same_stat(earlier, st) and stat.S_ISREG(st.st_mode):
        return earlier
    found = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    if not stat.S_ISREG(st.st_mode):  # symlinks (maybe to outside the project), folders
        return {**found, "skip": "not a regular file"}
    if st.st_size > ignore.MAX_FILE_BYTES:
        return {**found, "skip": "larger than 200 KB"}
    try:
        data = path.read_bytes()
    except OSError as exc:
        return {**found, "skip": f"unreadable ({exc.__class__.__name__})"}
    problem = ignore.content_problem(data)
    if problem:
        return {**found, "skip": problem}
    return {**found, "text": redact(_decode(data))[0]}


# Redacted text of the files that differed from the index at the end of the last turn, per
# project, so the next snapshot only reads and redacts what changed in between.
def _cache_path(root: Path) -> Path:
    return store.home() / "snapshots" / f"{project.key(root)}.json"


def _load_cache(root: Path) -> dict[str, dict[str, Any]]:
    data = store.read_json(_cache_path(root))
    if isinstance(data, dict) and data.get("root") == str(root):
        files = data.get("files")
        if isinstance(files, dict):
            return files
    return {}


def _save_cache(root: Path, files: dict[str, dict[str, Any]]) -> None:
    kept = {path: entry for path, entry in files.items() if "size" in entry}
    with contextlib.suppress(OSError):
        store.write_json(_cache_path(root), {"version": 1, "root": str(root), "files": kept})


def _same_stat(entry: dict[str, Any], st: os.stat_result) -> bool:
    return entry.get("size") == st.st_size and entry.get("mtime_ns") == st.st_mtime_ns


def _index_stat(gd: Path) -> list[int] | None:
    try:
        st = (gd / "index").stat()
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


# --- the two hooks ------------------------------------------------------------------------------


def load(session_id: str) -> dict[str, Any] | None:
    data = store.read_json(turn_dir(session_id) / "baseline.json")
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def discard(session_id: str) -> None:
    shutil.rmtree(turn_dir(session_id), ignore_errors=True)


def begin(session_id: str, prompt_id: str, root: Path, until: float | None = None) -> str:
    """Snapshot the project as the prompt is submitted. Returns what happened, for the log and
    tests: "started", "kept" (an interrupted turn's snapshot is reused) or "unavailable: ..."."""
    started = time.time()
    current = load(session_id)
    if (
        current is not None
        and current.get("root") == str(root)
        and started - float(current.get("started") or 0) < MAX_BASELINE_AGE
    ):
        return "kept"
    discard(session_id)
    try:
        reason = unavailable_reason(root)
        if reason:
            raise Unavailable(reason)
        _begin(session_id, prompt_id, root, started, Deadline(BEGIN_BUDGET, until))
    except Unavailable as exc:
        discard(session_id)
        if isinstance(exc, GitTimedOut):
            _mark_slow(root, "git status took too long")
        log(f"snapshot: unavailable for {root.name}, Edit/Write only this turn ({exc})")
        return f"unavailable: {exc}"
    return "started"


def _begin(session_id: str, prompt_id: str, root: Path, started: float, deadline: Deadline) -> None:
    gd = git_dir(root)
    if gd is None:
        raise Unavailable("not a git repository")
    folder = store.ensure_dir(turn_dir(session_id))
    copy = folder / "index"
    index_stat = _index_stat(gd)
    if index_stat is not None:
        try:
            shutil.copyfile(gd / "index", copy)
        except OSError as exc:
            raise Unavailable(f"can't copy the index ({exc.__class__.__name__})") from exc
    git = Git(root, gd)
    rules = ignore.ProjectIgnores(root)
    cache = _load_cache(root)
    files: dict[str, dict[str, Any]] = {}
    total = 0
    try:
        for rel in sorted(git.differing(copy, deadline)):
            if rules.reason(rel):
                continue
            if len(files) >= MAX_DIRTY_FILES:
                raise Unavailable(f"more than {MAX_DIRTY_FILES} uncommitted files")
            entry = _read(root, rel, cache)
            files[rel] = entry
            total += len(entry.get("text") or "")
            if total > MAX_BASELINE_BYTES:
                raise Unavailable("too much uncommitted text")
            deadline.left()
    except TimedOut as exc:
        if not isinstance(exc, GitTimedOut):
            # Out of time redacting: keep what was done, so the next prompt gets further.
            _save_cache(root, {**cache, **files})
            raise TimedOut(
                "too many changed files to read in time; continuing next prompt"
            ) from exc
        raise
    _save_cache(root, files)
    store.write_json(
        folder / "baseline.json",
        {
            "version": 1,
            "session_id": session_id,
            "prompt_id": prompt_id,
            "root": str(root),
            "started": started,
            "index": index_stat,
            "files": files,
        },
    )
    _not_slow(root)
    log(f"snapshot: started for {root.name} ({len(files)} uncommitted file(s))")


class Result:
    """The turn's changes from the snapshot. ``started`` is when the snapshot was taken: Edit/
    Write changes collected before it belong to an earlier turn."""

    __slots__ = ("changes", "started")

    def __init__(self, started: float, changes: list[dict[str, Any]]) -> None:
        self.started = started
        self.changes = changes


def finish(session_id: str, root: Path, until: float | None = None) -> Result | None:
    """Diff the project against the snapshot taken at the prompt. None: no snapshot (send the
    Edit/Write changes instead). The snapshot is deleted either way."""
    base = load(session_id)
    if base is None:
        return None
    try:
        if base.get("root") != str(root):
            raise Unavailable("the project changed")
        return _finish(session_id, root, base, Deadline(FINISH_BUDGET, until))
    except Unavailable as exc:
        if isinstance(exc, GitTimedOut):
            _mark_slow(root, "git status took too long")
        log(f"snapshot: no diff for {root.name}, sending Edit/Write changes ({exc})")
        return None
    finally:
        discard(session_id)


def _finish(session_id: str, root: Path, base: dict[str, Any], deadline: Deadline) -> Result:
    started = float(base.get("started") or 0)
    gd = git_dir(root)
    if gd is None:
        raise Unavailable("not a git repository any more")
    git = Git(root, gd)
    copy = turn_dir(session_id) / "index"
    before: dict[str, dict[str, Any]] = base.get("files") or {}

    # cat-file starts now, so its start-up overlaps status's (each costs 0.1 s on Windows).
    catfile = git.start(["cat-file", "--batch"], copy) if copy.exists() else None
    try:
        candidates = set(before) | git.differing(None, deadline)
        if _index_stat(gd) != base.get("index"):
            # The agent staged, committed, stashed, reset or switched branch: files whose index
            # entry changed may have changed on disk too, without differing from the new index.
            old_index, new_index = git.entries([copy, None], deadline)
            candidates |= {
                path.decode("utf-8", "surrogateescape")
                for path in old_index.keys() | new_index.keys()
                if old_index.get(path) != new_index.get(path)
            }
        rules = ignore.ProjectIgnores(root)
        candidates = {path for path in candidates if not rules.reason(path)}
        # Old text of files that matched the index at the prompt: what the copied index holds.
        need = sorted(path for path in candidates if path not in before)
        indexed = git.indexed(need, catfile, deadline) if catfile is not None else {}
    finally:
        if catfile is not None:
            stop(catfile)

    changes: list[dict[str, Any]] = []
    now: dict[str, dict[str, Any]] = {}  # files read, for the next turn's snapshot
    for rel in sorted(candidates):
        deadline.left()
        if len(changes) >= MAX_CHANGES:
            log(f"snapshot: more than {MAX_CHANGES} files changed; the rest are not sent")
            break
        change = _change(root, rel, before.get(rel), indexed, started, now)
        if change is not None:
            changes.append(change)
    _save_cache(root, {**before, **now})
    log(f"snapshot: {len(changes)} file(s) changed in {root.name} this turn")
    return Result(started, changes)


def _change(
    root: Path,
    rel: str,
    before: dict[str, Any] | None,
    indexed: dict[str, bytes | None],
    started: float,
    seen: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """The change to one file during the turn, or None. Files read and redacted in full go into
    ``seen`` (for the next turn's snapshot)."""
    if before is None and rel in indexed:
        return _change_from_index(root, rel, indexed[rel])

    # The file before the turn: its redacted copy, or nothing (new).
    old: str | None = None
    if before is not None:
        if "skip" in before:
            log(f"snapshot: skipped {rel} ({before['skip']} before the turn)")
            return None
        if not before.get("gone"):
            with contextlib.suppress(OSError):
                if _same_stat(before, os.lstat(root / rel)):
                    return None  # untouched during the turn
            old = str(before.get("text") or "")

    now = _read(root, rel, {})
    seen[rel] = now
    if "skip" in now:
        log(f"snapshot: skipped {rel} ({now['skip']})")
        return None
    new: str | None = None if now.get("gone") else str(now.get("text") or "")
    if old == new:
        return None
    if old is None and int(now.get("mtime_ns") or 0) < int(started * 1e9):
        # Not new: it existed, unchanged, but wasn't listed before (an ignore rule was removed).
        return None
    # Both sides are already redacted.
    found = hunks.cap(hunks.diff_hunks(old, new or ""))
    redactions = sum(line.count(_MARKER) for hunk in found for line in hunk["lines"])
    return _record(root, rel, found, redactions, created=old is None, deleted=new is None)


def _change_from_index(root: Path, rel: str, data: bytes | None) -> dict[str, Any] | None:
    """A file that matched the index before the turn: diff the raw texts, then redact only the
    hunks (as for Edit/Write), which is much faster than redacting both files in full."""
    if data is None:  # a submodule
        return None
    path = root / rel
    try:
        st = os.lstat(path)
        current: bytes | None = path.read_bytes() if stat.S_ISREG(st.st_mode) else b"\0"
    except FileNotFoundError:
        current = None
    except OSError as exc:
        log(f"snapshot: skipped {rel} (unreadable, {exc.__class__.__name__})")
        return None
    if current == data:
        return None  # only its file time changed
    for blob, when in ((data, "before the turn"), (current, "")):
        problem = None if blob is None else ignore.content_problem(blob)
        if problem:
            log(f"snapshot: skipped {rel} ({problem}{' ' + when if when else ''})")
            return None
    found = hunks.diff_hunks(_decode(data), "" if current is None else _decode(current))
    redactions = 0
    redacted = []
    for hunk in found:
        lines, n = redact_lines(hunk["lines"])
        redactions += n
        redacted.append({**hunk, "lines": lines})
    return _record(
        root, rel, hunks.cap(redacted), redactions, created=False, deleted=current is None
    )


def _record(
    root: Path, rel: str, found: list[hunks.Hunk], redactions: int, *, created: bool, deleted: bool
) -> dict[str, Any] | None:
    if not found:
        return None
    path, n = redact(rel)
    return {
        "at": time.time(),
        "root": str(root),
        "project": root.name,
        "path": path,
        "tool": "",  # set by turns.seal from the Edit/Write calls seen this turn, else "Bash"
        "language": project.language(rel),
        "hunks": found,
        "redactions": redactions + n,
        "created": created,
        "deleted": deleted,
    }


def prune(now: float | None = None) -> None:
    """Delete snapshots of sessions that never reached Stop (closed mid-turn)."""
    now = time.time() if now is None else now
    with contextlib.suppress(OSError):
        for folder in (store.home() / "turns").iterdir():
            with contextlib.suppress(OSError):
                if now - folder.stat().st_mtime > ABANDONED_SECONDS:
                    shutil.rmtree(folder, ignore_errors=True)
