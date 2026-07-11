"""verify_token + enforce_ask_rate_limit unit tests.

These exercise the dependency callables directly (without spinning up a
FastAPI server) since they're plain async functions whose contract is:

* ``verify_token`` — silently allow when AUTH_TOKEN is empty; raise 401
  otherwise unless header / query token matches.
* ``enforce_ask_rate_limit`` — raise 429 once an IP exceeds the budget.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app import security
from app.config import get_settings
from app.security import (
    _ASK_RATE_LIMIT_MAX_HITS,
    enforce_ask_rate_limit,
    verify_token,
)


class _FakeRequest:
    """Minimal stand-in for fastapi.Request used by enforce_ask_rate_limit."""

    def __init__(self, ip: str = "1.2.3.4") -> None:
        self.client = type("C", (), {"host": ip})()
        self.headers: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _clear_rate_buckets():
    """Each test starts with a clean slate so order doesn't matter."""
    security._ask_hits.clear()
    yield
    security._ask_hits.clear()


@pytest.fixture
def _patch_token(monkeypatch):
    """Helper to override the configured AUTH_TOKEN at runtime."""

    def _set(value: str) -> None:
        get_settings.cache_clear()  # type: ignore[attr-defined]
        monkeypatch.setenv("AUTH_TOKEN", value)

    return _set


async def test_verify_token_disabled_by_default(_patch_token):
    _patch_token("")
    # Should not raise even with no header/query
    await verify_token(x_auth_token=None, token=None)


async def test_verify_token_accepts_matching_header(_patch_token):
    _patch_token("s3cret")
    await verify_token(x_auth_token="s3cret", token=None)


async def test_verify_token_accepts_matching_query(_patch_token):
    _patch_token("s3cret")
    await verify_token(x_auth_token=None, token="s3cret")


async def test_verify_token_rejects_missing(_patch_token):
    _patch_token("s3cret")
    with pytest.raises(HTTPException) as exc:
        await verify_token(x_auth_token=None, token=None)
    assert exc.value.status_code == 401


async def test_verify_token_rejects_wrong(_patch_token):
    _patch_token("s3cret")
    with pytest.raises(HTTPException) as exc:
        await verify_token(x_auth_token="nope", token=None)
    assert exc.value.status_code == 401


async def test_rate_limit_allows_under_budget():
    req = _FakeRequest(ip="10.0.0.1")
    for _ in range(_ASK_RATE_LIMIT_MAX_HITS):
        await enforce_ask_rate_limit(req)


async def test_rate_limit_blocks_over_budget():
    req = _FakeRequest(ip="10.0.0.2")
    for _ in range(_ASK_RATE_LIMIT_MAX_HITS):
        await enforce_ask_rate_limit(req)
    with pytest.raises(HTTPException) as exc:
        await enforce_ask_rate_limit(req)
    assert exc.value.status_code == 429


async def test_rate_limit_per_ip_isolated():
    a = _FakeRequest(ip="10.0.0.3")
    b = _FakeRequest(ip="10.0.0.4")
    for _ in range(_ASK_RATE_LIMIT_MAX_HITS):
        await enforce_ask_rate_limit(a)
    # b should still be allowed; a's quota doesn't leak.
    for _ in range(_ASK_RATE_LIMIT_MAX_HITS):
        await enforce_ask_rate_limit(b)
