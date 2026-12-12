"""Which files never leave the machine.

A file is skipped when any of these match (each is checked on its own, so a ``!pattern`` in one
can't re-include a file another one excludes):

1. the built-in list below (secrets, lock files, binaries, minified files);
2. ``.gitignore`` files from the project root down to the file's folder, plus ``.git/info/exclude``;
3. ``.mindstitchignore`` files, same places, same syntax as ``.gitignore``;
4. the file is binary (a NUL byte) or larger than 200 KB.

The matcher follows gitignore rules: ``#`` comments, ``!`` negation, a trailing ``/`` for
folders only, a ``/`` inside the pattern anchors it to the ignore file's folder, ``*``, ``?``,
``[...]`` and ``**``; if a folder is ignored, everything in it is.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

MAX_FILE_BYTES = 200 * 1024

BUILTIN_PATTERNS = """
# Secrets and credentials
.env
.env.*
*.env
*.pem
*.key
*.p12
*.pfx
*.jks
*.keystore
*.asc
*.gpg
id_rsa
id_dsa
id_ecdsa
id_ed25519
.npmrc
.pypirc
.netrc
.pgpass
.htpasswd
credentials
credentials.*
secrets.*
secret.*
*.tfvars
*.tfstate
*.tfstate.*
.git/
# Lock files
*.lock
package-lock.json
npm-shrinkwrap.json
pnpm-lock.yaml
bun.lockb
go.sum
packages.lock.json
# Minified and generated
*.min.js
*.min.css
*.map
# Binaries
*.png
*.jpg
*.jpeg
*.gif
*.bmp
*.ico
*.webp
*.tif
*.tiff
*.psd
*.pdf
*.zip
*.gz
*.tgz
*.bz2
*.xz
*.7z
*.rar
*.jar
*.war
*.class
*.exe
*.dll
*.so
*.dylib
*.o
*.a
*.lib
*.obj
*.pyc
*.pyo
*.whl
*.bin
*.dat
*.db
*.sqlite
*.sqlite3
*.mp3
*.mp4
*.wav
*.ogg
*.flac
*.mov
*.avi
*.mkv
*.webm
*.woff
*.woff2
*.ttf
*.otf
*.eot
*.wasm
*.iso
*.dmg
*.pkg
*.deb
*.rpm
*.msi
*.apk
*.ipa
*.pdb
*.npy
*.npz
*.pkl
*.pickle
*.parquet
*.h5
*.onnx
*.pt
*.pth
*.ckpt
*.safetensors
"""


class Rule:
    """One pattern line. ``base`` is the ignore file's folder relative to the project root
    ("" for the root). (A plain class: dataclasses is slow to import in a hook.)"""

    __slots__ = ("base", "dir_only", "negate", "regex")

    def __init__(self, base: str, regex: re.Pattern[str], negate: bool, dir_only: bool) -> None:
        self.base = base
        self.regex = regex
        self.negate = negate
        self.dir_only = dir_only


def _translate(body: str) -> str:
    """gitignore glob → regex body (no anchors)."""
    out: list[str] = []
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if body.startswith("**/", i) and (i == 0 or body[i - 1] == "/"):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("**", i) and (i == 0 or body[i - 1] == "/") and i + 2 == n:
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            start = i + 1
            if body[start : start + 1] in {"!", "^"}:
                start += 1
            if body[start : start + 1] == "]":  # a leading ] is a literal
                start += 1
            j = body.find("]", start)
            if j == -1:
                out.append(re.escape(c))
                i += 1
            else:
                inner = body[i + 1 : j]
                negated = inner[:1] in {"!", "^"}
                if negated:
                    inner = inner[1:]
                inner = inner.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
                out.append("[" + ("^" if negated else "") + inner + "]")
                i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(body[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


# Like git's core.ignorecase, which git turns on for the usual Windows and macOS file systems.
CASE_INSENSITIVE = sys.platform in {"win32", "darwin"}


def parse(text: str, base: str = "", *, ignore_case: bool = CASE_INSENSITIVE) -> list[Rule]:
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    rules: list[Rule] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        # Trailing spaces are ignored unless escaped with a backslash.
        stripped = line.rstrip(" ")
        if stripped.endswith("\\") and len(stripped) < len(line):
            stripped += " "
        line = stripped
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate or line.startswith(("\\!", "\\#")):
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        line = line.lstrip("/")
        body = _translate(line)
        prefix = "" if anchored else "(?:.*/)?"
        rules.append(Rule(base, re.compile(f"^{prefix}{body}$", flags), negate, dir_only))
    return rules


def _matches(rules: list[Rule], path: str, is_dir: bool) -> bool:
    """Last matching rule wins (gitignore semantics) for this exact path."""
    ignored = False
    for rule in rules:
        if rule.base:
            if not path.startswith(rule.base + "/"):
                continue
            rel = path[len(rule.base) + 1 :]
        else:
            rel = path
        if rule.dir_only and not is_dir:
            continue
        if rule.regex.match(rel):
            ignored = not rule.negate
    return ignored


def is_ignored(rules: list[Rule], relpath: str) -> bool:
    """``relpath`` is '/'-separated and relative to the project root. A file is ignored when
    it, or any folder above it, is ignored."""
    parts = [p for p in relpath.split("/") if p]
    for i in range(1, len(parts) + 1):
        if _matches(rules, "/".join(parts[:i]), is_dir=i < len(parts)):
            return True
    return False


BUILTIN_RULES = parse(BUILTIN_PATTERNS, ignore_case=True)


class ProjectIgnores:
    """Ignore rules for one project root, loaded lazily per folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[tuple[str, str], list[Rule]] = {}

    def _load(self, file: str, base: str) -> list[Rule]:
        """Rules from ``root/file``, applying to paths under ``base``."""
        key = (file, base)
        if key not in self._cache:
            try:
                text = (self.root / file).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            self._cache[key] = parse(text, base)
        return self._cache[key]

    def _rules(self, name: str, relpath: str) -> list[Rule]:
        parts = relpath.split("/")[:-1]
        # .git/info/exclude applies from the root, like the root .gitignore.
        rules = self._load(".git/info/exclude", "") if name == ".gitignore" else []
        for i in range(len(parts) + 1):
            folder = "/".join(parts[:i])
            rules = rules + self._load(f"{folder}/{name}" if folder else name, folder)
        return rules

    def reason(self, relpath: str) -> str | None:
        """Why ``relpath`` is skipped, or None to collect it."""
        if is_ignored(BUILTIN_RULES, relpath):
            return "built-in skip list"
        for name in (".gitignore", ".mindstitchignore"):
            if is_ignored(self._rules(name, relpath), relpath):
                return name
        return None


def content_problem(data: bytes) -> str | None:
    """Binary or too large: never sent."""
    if len(data) > MAX_FILE_BYTES:
        return "larger than 200 KB"
    if b"\x00" in data[:8192]:
        return "binary"
    return None
