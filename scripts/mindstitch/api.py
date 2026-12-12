"""HTTP calls to the Mindstitch server (urllib, standard library).

Every request sends ``X-Mindstitch-Client: claude-plugin/<version>``; signed-in requests send
``Authorization: Bearer ms_...`` exactly (the server treats only that form as a device request).
Redirects are never followed: urllib would forward the Authorization header to the new host.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from mindstitch import CLIENT_HEADER_VALUE, VERSION

CLIENT_HEADER = "X-Mindstitch-Client"
IDEMPOTENCY_HEADER = "Idempotency-Key"


class Offline(Exception):
    """The server could not be reached (network error, timeout, DNS)."""


@dataclass
class Response:
    status: int
    data: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def detail(self) -> str:
        detail = self.data.get("detail")
        return detail if isinstance(detail, str) else ""

    def retry_after(self, default: float = 30.0) -> float:
        raw = self.headers.get("retry-after", "")
        try:
            return max(1.0, min(float(raw), 3600.0))
        except ValueError:
            return default


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _parse(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def headers_for(token: str | None = None, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {
        CLIENT_HEADER: CLIENT_HEADER_VALUE,
        "User-Agent": f"mindstitch-claude-plugin/{VERSION}",
        "Accept": "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token.strip()
    if idempotency_key:
        headers[IDEMPOTENCY_HEADER] = idempotency_key
    return headers


def call(
    method: str,
    server: str,
    path: str,
    *,
    token: str | None = None,
    json_body: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    idempotency_key: str | None = None,
    timeout: float = 10.0,
) -> Response:
    headers = headers_for(token, idempotency_key)
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("ascii")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(  # noqa: S310 (the URL is the configured http(s) server)
        server.rstrip("/") + path, data=data, method=method, headers=headers
    )
    try:
        with _opener.open(request, timeout=timeout) as resp:
            return Response(
                resp.status, _parse(resp.read()), {k.lower(): v for k, v in resp.headers.items()}
            )
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except OSError:
            body = b""
        return Response(exc.code, _parse(body), {k.lower(): v for k, v in exc.headers.items()})
    except (TimeoutError, urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        raise Offline(str(getattr(exc, "reason", exc))) from exc
