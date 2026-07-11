"""Lightweight, optional security primitives.

Two pieces:

1. :func:`verify_token` — FastAPI dependency. When ``AUTH_TOKEN`` is set in
   ``.env``, every request through the protected routers must carry a
   matching ``X-Auth-Token`` header or ``?token=<value>`` query string.
   The query-string fallback exists because ``EventSource`` (used by the
   SSE stream) cannot send custom headers from JS.

2. :func:`enforce_ask_rate_limit` — in-memory IP rate limiter for the
   ``/ask`` endpoint, since that's the easiest way for an attacker to
   burn DeepSeek credits without uploading anything. 5 requests per
   minute per IP is the default budget.

Both are no-ops when the corresponding settings are disabled, keeping
the single-user case unchanged.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Deque, Dict, Optional

from fastapi import Header, HTTPException, Query, Request, status

from .config import get_settings


# ---------------------------------------------------------------------------
# Token auth
# ---------------------------------------------------------------------------


async def verify_token(
    x_auth_token: Optional[str] = Header(default=None, alias="X-Auth-Token"),
    token: Optional[str] = Query(default=None),
) -> None:
    """Reject requests when AUTH_TOKEN is set and the caller didn't supply
    a matching header / query. No-op when AUTH_TOKEN is empty.
    """
    expected = (get_settings().auth_token or "").strip()
    if not expected:
        return
    provided = (x_auth_token or token or "").strip()
    if provided != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未授权：请在请求头加 X-Auth-Token 或 URL 上加 ?token=...",
        )


# ---------------------------------------------------------------------------
# Per-IP rate limiter for /ask
# ---------------------------------------------------------------------------

_ASK_RATE_LIMIT_WINDOW_S: float = 60.0
_ASK_RATE_LIMIT_MAX_HITS: int = 5

# IP -> sliding window of recent request timestamps (seconds since epoch).
_ask_hits: Dict[str, Deque[float]] = {}


def _client_ip(request: Request) -> str:
    """Best-effort client IP. Trusts X-Forwarded-For first hop when present."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def enforce_ask_rate_limit(request: Request) -> None:
    """Allow up to ``_ASK_RATE_LIMIT_MAX_HITS`` /ask calls per IP within the
    rolling ``_ASK_RATE_LIMIT_WINDOW_S`` seconds. Reject with 429 otherwise.
    """
    ip = _client_ip(request)
    now = time.monotonic()
    cutoff = now - _ASK_RATE_LIMIT_WINDOW_S
    bucket = _ask_hits.setdefault(ip, deque(maxlen=_ASK_RATE_LIMIT_MAX_HITS * 4))
    # Drop entries older than the window.
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= _ASK_RATE_LIMIT_MAX_HITS:
        retry_in = int(_ASK_RATE_LIMIT_WINDOW_S - (now - bucket[0]) + 0.5)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"提问太频繁了，请 {max(retry_in, 1)} 秒后再试",
        )
    bucket.append(now)
