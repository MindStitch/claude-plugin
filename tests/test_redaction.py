"""Secret redaction (mindstitch/ingest/redaction.py). The plugin repo runs the same cases."""

import pytest

from mindstitch.redaction import redact, redact_lines

# Strings assembled at runtime so this file itself doesn't trip secret scanners.
FAKE = {
    "anthropic": "sk-ant-api03-" + "a1B2c3D4e5F6g7H8i9J0" * 2,
    "openai": "sk-proj-" + "Zx9Yw8Vu7Ts6Rq5Po4Nm3Lk2" * 2,
    "aws": "AKIA" + "IOSFODNN7EXAMPLE",
    "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "github_pat": "github_pat_" + "11ABCDEFG0123456789_" + "abcdefghijklmnopqrstuvwxyz0123456789AB",
    "stripe": "sk_live_" + "51HxYzAbCdEfGhIjKlMnOpQr",
    "slack": "xoxb-" + "123456789012-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx",
    "google": "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "jwt": "eyJhbGciOiJIUzI1NiJ9"
    + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0"
    + ".dBjftJeZ4CVPmB92K27uhbUJU1p1r",
    "mindstitch": "ms_" + "0123456789abcdef0123456789abcdef" + "_" + "A" * 21 + "b" * 22,
}


@pytest.mark.parametrize(
    ("text", "secret", "label"),
    [
        (f'client = Anthropic(api_key="{FAKE["anthropic"]}")', FAKE["anthropic"], "ANTHROPIC"),
        (f"OPENAI_API_KEY={FAKE['openai']}", FAKE["openai"], "OPENAI"),
        (f"aws_access_key_id = {FAKE['aws']}", FAKE["aws"], "AWS"),
        (f"token: {FAKE['github']}", FAKE["github"], "GITHUB"),
        (f"GH={FAKE['github_pat']}", FAKE["github_pat"], "GITHUB"),
        (f"stripe.api_key = '{FAKE['stripe']}'", FAKE["stripe"], "STRIPE"),
        (f"SLACK={FAKE['slack']}", FAKE["slack"], "SLACK"),
        (f"maps = '{FAKE['google']}'", FAKE["google"], "GOOGLE"),
        (f"Authorization: Bearer {FAKE['jwt']}", FAKE["jwt"], "JWT"),
        (f"MINDSTITCH_TOKEN={FAKE['mindstitch']}", FAKE["mindstitch"], "MINDSTITCH"),
        ("DATABASE_URL=postgres://app:hunter2pw@db:5432/x", "hunter2pw", "URL_CREDENTIALS"),
        ('MONGO = "mongodb+srv://u:pa55word@cluster0"', "pa55word", "URL_CREDENTIALS"),
        ("Server=db;User Id=sa;Password=Sup3rSecret;", "Sup3rSecret", "CONNECTION_PASSWORD"),
        ('db_password = "correct-horse-battery"', "correct-horse-battery", "SECRET"),
        ('{"client_secret": "abc123def456"}', "abc123def456", "SECRET"),
        ("export API_TOKEN=abcdef123456", "abcdef123456", "SECRET"),
        ("Done: `.env` now has `SECRET=abc123def456`.", "abc123def456", "SECRET"),
        ("Run DB_PASSWORD=hunter2hunter npm start", "hunter2hunter", "SECRET"),
        (
            'blob = "Zk9xT2pQa1J3eUw4bU5vQ3ZhYjEyMzQ1Njc4OTBhYmNkZWY"',
            "Zk9xT2pQa1J3eUw4bU5vQ3ZhYjEyMzQ1Njc4OTBhYmNkZWY",
            "HIGH_ENTROPY",
        ),
    ],
)
def test_secrets_are_redacted(text: str, secret: str, label: str) -> None:
    redacted, count = redact(text)
    assert secret not in redacted
    assert f"[REDACTED:{label}" in redacted
    assert count >= 1


@pytest.mark.parametrize(
    "text",
    [
        'password = request.POST["password"]',
        'label = "Enter your password"',
        "token = get_token(user)",
        'sha = "da39a3ee5e6b4b0d3255bfef95601890afd80709"',
        'id = "123e4567-e89b-12d3-a456-426614174000"',
        "class VeryLongIdentifierNameForSomethingImportant: pass",
        "def test_secrets_are_redacted_before_saving_to_database(): ...",
        "https://example.com/docs/getting-started/installation",
        "café = 'naïve résumé' 🙂",
        "Set MAX_TOKENS=4096 for long answers; the API_KEY variable is read at startup.",
        "self.API_KEY=load()",
    ],
)
def test_ordinary_code_is_kept(text: str) -> None:
    assert redact(text) == (text, 0)


def test_private_key_block_keeps_line_count() -> None:
    text = "a\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\nxyz\n-----END RSA PRIVATE KEY-----\nb"
    redacted, count = redact(text)
    assert count == 1
    assert redacted.count("\n") == text.count("\n")
    assert redacted.startswith("a\n[REDACTED:PRIVATE_KEY]")
    assert redacted.endswith("\nb")
    assert "MIIabc" not in redacted


def test_private_key_without_end_is_redacted_to_the_end() -> None:
    redacted, _ = redact("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n")
    assert "b3BlbnNzaC1rZXk" not in redacted


def test_redact_lines_keeps_prefixes_across_lines() -> None:
    lines = [
        " key = load()",
        "+-----BEGIN PRIVATE KEY-----",
        "+MIIabc",
        "+-----END PRIVATE KEY-----",
    ]
    redacted, count = redact_lines(lines)
    assert count == 1
    assert [line[0] for line in redacted] == [" ", "+", "+", "+"]
    assert redacted[0] == " key = load()"
    assert "MIIabc" not in "".join(redacted)
    assert redact_lines([]) == ([], 0)


def test_count_is_per_secret() -> None:
    text = f"a={FAKE['aws']}\nb={FAKE['github']}\nc = 'plain'"
    _, count = redact(text)
    assert count == 2
