"""The project a file belongs to, the file's path inside it, and its language.

The project root is the git work tree that contains Claude Code's project folder
(``CLAUDE_PROJECT_DIR``, else the hook's ``cwd``), or that folder itself outside git. Only the
root's folder name is sent as ``project``; paths are relative to the root and '/'-separated.
Files outside the root are never sent.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

LANGUAGES = {
    ".py": "python", ".pyi": "python", ".ipynb": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".scala": "scala", ".rb": "ruby", ".php": "php", ".cs": "csharp", ".fs": "fsharp",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".m": "objective-c", ".mm": "objective-c", ".swift": "swift", ".dart": "dart",
    ".lua": "lua", ".r": "r", ".jl": "julia", ".ex": "elixir", ".exs": "elixir",
    ".erl": "erlang", ".hs": "haskell", ".ml": "ocaml", ".clj": "clojure", ".zig": "zig",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".ps1": "powershell",
    ".sql": "sql", ".html": "html", ".htm": "html", ".css": "css", ".scss": "scss",
    ".sass": "sass", ".less": "less", ".vue": "vue", ".svelte": "svelte",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".xml": "xml",
    ".md": "markdown", ".rst": "restructuredtext", ".tf": "terraform", ".proto": "protobuf",
    ".graphql": "graphql", ".gql": "graphql",
}  # fmt: skip
FILENAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "jenkinsfile": "groovy"}


def find_root(start: str | os.PathLike[str]) -> Path:
    base = Path(start).resolve()
    for folder in (base, *base.parents):
        if (folder / ".git").exists():
            return folder
    return base


def root_for(hook_input: dict[str, object]) -> Path:
    start = os.environ.get("CLAUDE_PROJECT_DIR") or str(hook_input.get("cwd") or "") or os.getcwd()
    return find_root(start)


def relative_path(root: Path, file_path: str) -> str | None:
    """'/'-separated path of ``file_path`` inside ``root``, or None if it is outside."""
    try:
        target = Path(file_path)
        if not target.is_absolute():
            target = root / target
        rel = os.path.relpath(target.resolve(), root)
    except (OSError, ValueError):  # ValueError: another drive on Windows
        return None
    rel = rel.replace("\\", "/")
    if rel == "." or rel == ".." or rel.startswith("../") or os.path.isabs(rel):
        return None
    return rel


def language(relpath: str) -> str:
    name = relpath.rsplit("/", 1)[-1].lower()
    if name in FILENAMES:
        return FILENAMES[name]
    return LANGUAGES.get(os.path.splitext(name)[1], "")


def key(root: Path) -> str:
    """Stable id for a project root (for pause markers)."""
    return hashlib.sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()[:16]
