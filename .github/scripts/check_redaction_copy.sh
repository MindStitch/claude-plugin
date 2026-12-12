#!/bin/sh
# Fails if scripts/mindstitch/redaction.py is not byte-for-byte platform's
# mindstitch/ingest/redaction.py on main, or if tests/test_redaction.py differs from platform's
# tests/test_redaction.py other than its import line.
#
# The platform repo is private: this needs PLATFORM_READ_TOKEN, a fine-grained token with
# read-only "Contents" access to MindStitch/platform only (see README, "Development").
# Without it, pull requests get a warning (forks never see secrets) and every other run fails.
set -eu

repo="MindStitch/platform"
if [ -z "${PLATFORM_READ_TOKEN:-}" ]; then
  if [ "${EVENT_NAME:-}" = "pull_request" ]; then
    echo "::warning::PLATFORM_READ_TOKEN is not set, so the redaction copy was not compared with $repo."
    exit 0
  fi
  echo "::error::PLATFORM_READ_TOKEN is not set: can't compare redaction.py with $repo. See README, Development."
  exit 1
fi

fetch() {
  curl --fail --silent --show-error --location \
    -H "Authorization: Bearer $PLATFORM_READ_TOKEN" \
    -H "Accept: application/vnd.github.raw" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/$repo/contents/$1?ref=main"
}

tmp=$(mktemp -d)
fetch mindstitch/ingest/redaction.py > "$tmp/redaction.py"
fetch tests/test_redaction.py \
  | sed 's/^from mindstitch.ingest.redaction import redact, redact_lines$/from mindstitch.redaction import redact, redact_lines/' \
  > "$tmp/test_redaction.py"

status=0
if ! cmp -s "$tmp/redaction.py" scripts/mindstitch/redaction.py; then
  echo "::error file=scripts/mindstitch/redaction.py::differs from $repo main:mindstitch/ingest/redaction.py. Copy it byte for byte."
  diff -u "$tmp/redaction.py" scripts/mindstitch/redaction.py || true
  status=1
fi
if ! cmp -s "$tmp/test_redaction.py" tests/test_redaction.py; then
  echo "::error file=tests/test_redaction.py::differs from $repo main:tests/test_redaction.py (other than the import line)."
  diff -u "$tmp/test_redaction.py" tests/test_redaction.py || true
  status=1
fi
[ "$status" -eq 0 ] && echo "redaction.py and its tests match $repo main."
exit "$status"
