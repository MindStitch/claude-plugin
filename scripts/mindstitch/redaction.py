"""Secret redaction for ingested code. Standard library only.

The plugin redacts before anything leaves the developer's machine; the server runs the same
rules again before saving, as a second line of defence. Keep this file identical in both repos
(``platform/mindstitch/ingest/redaction.py`` and ``claude-plugin/scripts/mindstitch/redaction.py``);
both test suites share the same cases.

``redact(text)`` never changes the number of lines, so diff line numbers stay valid: a
multi-line match (a private key block) is replaced by its label followed by the same number of
line breaks.
"""

import math
import re
from collections import Counter
from collections.abc import Callable
from re import Match

# Names that hint at a secret (not a secret itself).
_SECRET_NAME = (
    r"(?:api[_-]?key|apikey|secret|password|passwd|pwd|token|access[_-]?key|private[_-]?key"  # noqa: S105
    r"|credentials?|auth)"
)

# (label, pattern). Order matters: specific formats first, generic rules last.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "PRIVATE_KEY",
        re.compile(
            r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----[\s\S]*?"
            r"(?:-----END[A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----|\Z)"
        ),
    ),
    ("MINDSTITCH_TOKEN", re.compile(r"\bms_[0-9a-f]{32}_[A-Za-z0-9_-]{43}")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    (
        "STRIPE_KEY",
        re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}|\bwhsec_[A-Za-z0-9]{20,}"),
    ),
    ("SLACK_TOKEN", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("SLACK_WEBHOOK", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+")),
    ("GOOGLE_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    (
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    # scheme://user:password@host — any scheme (postgres, mysql, mongodb+srv, redis, amqp, https)
    (
        "URL_CREDENTIALS",
        re.compile(r"\b(?P<pre>[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s:/@'\"`]+:[^\s@'\"`]+(?P<post>@)"),
    ),
    # Password=...; in ADO/JDBC style connection strings
    (
        "CONNECTION_PASSWORD",
        re.compile(r"(?i)\b(?P<pre>(?:password|pwd)\s*=\s*)[^;'\"`\s]{4,}(?=;|$)"),
    ),
]

# name = "value" / "name": "value" with a secret-looking name and a value without spaces.
_ASSIGNMENT = re.compile(
    rf"(?i)(\b[\w-]*{_SECRET_NAME}[\w-]*[\"']?\s*(?::|=|:=|=>)\s*)([\"'`])([^\"'`\s]{{6,}})\2"
)
# NAME=value in env files, shell commands and prose (an agent's "`.env` has `SECRET=...`"):
# upper-case secret-looking name at the start of a line or after a space, quote, backtick, ( or ;
# and an unquoted value.
_ENV_LINE = re.compile(
    r"(?m)((?:^|(?<=[\s`'\"(;]))\s*(?:export\s+)?[A-Z0-9_]*"
    r"(?:KEY|SECRET|PASSWORD|PASSWD|PWD|TOKEN|CREDENTIALS?)[A-Z0-9_]*\s*=\s*)([^\s\"'#`]{6,})"
)
# Long random-looking strings: candidates for the entropy check.
_CANDIDATE = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_HEX = re.compile(r"^[0-9a-fA-F]+$")
MIN_ENTROPY = 4.2  # bits per character; random base64 of this length is ~4.6+, words ~3-4

REDACTED = "[REDACTED:{label}]"
_MARK = "[REDACTED:"


def _shannon_entropy(value: str) -> float:
    counts = Counter(value)
    total = len(value)
    return -sum(n / total * math.log2(n / total) for n in counts.values())


def _looks_random(value: str) -> bool:
    if _HEX.match(value):  # hashes and checksums (git SHAs, integrity) are not secrets
        return False
    has_classes = (
        any(c.islower() for c in value)
        and any(c.isupper() for c in value)
        and any(c.isdigit() for c in value)
    )
    return has_classes and _shannon_entropy(value) >= MIN_ENTROPY


def _keep_lines(label: str) -> Callable[[Match[str]], str]:
    def replace(match: Match[str]) -> str:
        groups = match.groupdict()
        return (
            (groups.get("pre") or "")
            + REDACTED.format(label=label)
            + (groups.get("post") or "")
            + "\n" * match.group(0).count("\n")
        )

    return replace


def redact(text: str) -> tuple[str, int]:
    """Return ``text`` with secrets replaced, and how many were replaced."""
    total = 0
    for label, pattern in _PATTERNS:
        text, n = pattern.subn(_keep_lines(label), text)
        total += n

    def assignment(match: Match[str]) -> str:
        if match.group(3).startswith(_MARK):
            return match.group(0)
        quote = match.group(2)
        return f"{match.group(1)}{quote}{REDACTED.format(label='SECRET')}{quote}"

    def env_line(match: Match[str]) -> str:
        if match.group(2).startswith(_MARK):
            return match.group(0)
        return match.group(1) + REDACTED.format(label="SECRET")

    def entropy(match: Match[str]) -> str:
        value = match.group(0)
        return REDACTED.format(label="HIGH_ENTROPY") if _looks_random(value) else value

    for pattern, replace in (
        (_ASSIGNMENT, assignment),
        (_ENV_LINE, env_line),
        (_CANDIDATE, entropy),
    ):
        before = text.count(_MARK)
        text = pattern.sub(replace, text)
        total += text.count(_MARK) - before
    return text, total


def redact_lines(lines: list[str]) -> tuple[list[str], int]:
    """Redact diff lines (each starting with ``+``, ``-`` or a space) as one text, so secrets
    spanning lines are caught; prefixes and line count are kept."""
    if not lines:
        return lines, 0
    prefixes = [line[:1] for line in lines]
    body, count = redact("\n".join(line[1:] for line in lines))
    redacted = body.split("\n")
    return [p + line for p, line in zip(prefixes, redacted, strict=True)], count
