"""Ignore rules: built-in skip list, .gitignore, .mindstitchignore, size and binary checks."""

from pathlib import Path

import pytest

from mindstitch import ignore
from mindstitch.ignore import BUILTIN_RULES, ProjectIgnores, is_ignored, parse


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "config/.env.production",
        "deploy/prod.env",
        "certs/server.pem",
        "keys/signing.key",
        "secrets.yaml",
        "app/secrets.json",
        "credentials.json",
        "home/.npmrc",
        "id_ed25519",
        "infra/terraform.tfstate",
        "package-lock.json",
        "web/yarn.lock",
        "poetry.lock",
        "uv.lock",
        "Cargo.lock",
        "go.sum",
        "pnpm-lock.yaml",
        "logo.PNG",
        "dist/app.min.js",
        "lib/native.so",
        ".git/config",
    ],
)
def test_builtin_list_skips(path: str) -> None:
    assert is_ignored(BUILTIN_RULES, path)


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "README.md",
        "envelope.py",
        "docs/env.md",
        "src/keyboard.ts",
        "secrets_manager.py",
        "src/lock.py",
        "tests/test_credentials_flow.py",
    ],
)
def test_builtin_list_keeps_ordinary_files(path: str) -> None:
    assert not is_ignored(BUILTIN_RULES, path)


GITIGNORE = """
# comment
build/
*.log
!keep.log
/root_only.txt
**/generated/**
doc/**/*.tmp
[Bb]in/
\\#hash.txt
"""
GITIGNORE += "trailing.txt   \n"  # trailing spaces are ignored


@pytest.mark.parametrize(
    ("path", "ignored"),
    [
        ("build/out.js", True),
        ("src/build/out.js", True),  # unanchored folder pattern matches at any depth
        ("build.py", False),  # build/ only matches folders
        ("debug.log", True),
        ("src/deep/x.log", True),
        ("keep.log", False),  # negation
        ("root_only.txt", True),
        ("src/root_only.txt", False),  # anchored
        ("a/generated/b/c.py", True),
        ("generated.py", False),
        ("doc/x.tmp", True),
        ("doc/a/b/x.tmp", True),
        ("src/doc/x.tmp", False),
        ("bin/tool", True),
        ("Bin/tool", True),
        ("#hash.txt", True),
        ("trailing.txt", True),
        ("src/main.py", False),
    ],
)
def test_gitignore_patterns(path: str, ignored: bool) -> None:
    assert is_ignored(parse(GITIGNORE), path) is ignored


def test_file_in_ignored_folder_cannot_be_reincluded() -> None:
    rules = parse("logs/\n!logs/keep.txt\n")
    assert is_ignored(rules, "logs/keep.txt")


def test_project_ignores_reads_nested_files(project: Path) -> None:
    (project / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    (project / "pkg").mkdir()
    (project / "pkg" / ".gitignore").write_text("local.py\n/only_here.py\n", encoding="utf-8")
    (project / ".mindstitchignore").write_text("vendor/\nprivate_notes.md\n", encoding="utf-8")
    (project / ".git" / "info").mkdir()
    (project / ".git" / "info" / "exclude").write_text("scratch.py\n", encoding="utf-8")
    rules = ProjectIgnores(project)
    assert rules.reason("x.tmp") == ".gitignore"
    assert rules.reason("pkg/local.py") == ".gitignore"
    assert rules.reason("pkg/sub/local.py") == ".gitignore"
    assert rules.reason("local.py") is None  # pkg/.gitignore applies only under pkg/
    assert rules.reason("pkg/only_here.py") == ".gitignore"
    assert rules.reason("pkg/sub/only_here.py") is None
    assert rules.reason("vendor/lib.py") == ".mindstitchignore"
    assert rules.reason("docs/private_notes.md") == ".mindstitchignore"
    assert rules.reason("scratch.py") == ".gitignore"
    assert rules.reason(".env") == "built-in skip list"
    assert rules.reason("src/app.py") is None


def test_mindstitchignore_cannot_reinclude_what_git_ignores(project: Path) -> None:
    (project / ".gitignore").write_text("generated.py\n", encoding="utf-8")
    (project / ".mindstitchignore").write_text("!generated.py\n!.env\n", encoding="utf-8")
    rules = ProjectIgnores(project)
    assert rules.reason("generated.py") == ".gitignore"
    assert rules.reason(".env") == "built-in skip list"


def test_content_problems() -> None:
    assert ignore.content_problem(b"x" * (200 * 1024 + 1)) == "larger than 200 KB"
    assert ignore.content_problem(b"x" * (200 * 1024)) is None
    assert ignore.content_problem(b"abc\x00def") == "binary"
    assert ignore.content_problem("café 🙂".encode()) is None
