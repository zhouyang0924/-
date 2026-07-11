"""Password hashing + session-token authentication.

Layered on top of the existing optional ``AUTH_TOKEN`` shared-secret
backdoor so:

- Single-tenant / dev / smoke-test deploys can keep using ``AUTH_TOKEN``
  unchanged (no accounts required).
- Multi-tenant deploys flip a switch by simply registering at least one
  user; the routes then require a valid session.

The split is enforced by :func:`get_current_user`: it returns a real
``User`` row whenever a session token is present, or returns ``None``
(meaning "single-tenant mode") when only the legacy shared secret is
configured. Routes use :func:`require_user` when an authenticated user
is mandatory, and :func:`current_user_or_legacy` when both modes are
acceptable.
"""

from __future__ import annotations

import logging
import secrets
import warnings
from typing import Optional

from fastapi import Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .db import get_db
from .models import Session, User

# passlib spits a benign "trapped error reading bcrypt version" line on
# startup with bcrypt 4.x because passlib looks for ``__about__`` which
# was removed upstream. The hashing itself works; silence the warning so
# logs stay clean.
warnings.filterwarnings("ignore", message=r".*trapped.*bcrypt.*")

from passlib.context import CryptContext  # noqa: E402  (after warning filter)

logger = logging.getLogger(__name__)

# Bcrypt rounds: 12 is the current "interactive" sweet-spot (~250 ms on
# modern hardware). High enough to slow brute-force, low enough that the
# login round-trip stays snappy.
_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__rounds=12)


# ---------------------------------------------------------------------------
# Password helpers
# ---------------------------------------------------------------------------


def hash_password(plain: str) -> str:
    """Return a passlib-encoded bcrypt digest for ``plain``."""
    return _pwd_ctx.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """Constant-time compare ``plain`` against the stored digest.

    Defensive on malformed hashes (returns ``False`` instead of raising)
    so a corrupt DB row can't poison the login flow.
    """
    if not hashed:
        return False
    try:
        return _pwd_ctx.verify(plain, hashed)
    except Exception:  # noqa: BLE001
        return False


def needs_rehash(hashed: str) -> bool:
    """Whether the stored digest should be re-hashed on next login (e.g.
    when we bump the bcrypt round count). Caller decides what to do."""
    if not hashed:
        return False
    try:
        return _pwd_ctx.needs_update(hashed)
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Session tokens
# ---------------------------------------------------------------------------

# 32 bytes → 43-char URL-safe string. Plenty of entropy; fits in our
# String(64) column with room to spare.
_TOKEN_BYTES = 32


def generate_session_token() -> str:
    """Cryptographically random URL-safe token suitable for cookies / Authorization headers."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


async def create_session(
    db: AsyncSession, user: User, *, user_agent: str = ""
) -> Session:
    """Persist a fresh session row tied to ``user`` and return it."""
    sess = Session(
        token=generate_session_token(),
        user_id=user.id,
        user_agent=(user_agent or "")[:255],
    )
    db.add(sess)
    await db.commit()
    await db.refresh(sess)
    return sess


async def revoke_session(db: AsyncSession, token: str) -> bool:
    """Delete a single session by token. Returns whether anything was deleted."""
    if not token:
        return False
    sess = await db.get(Session, token)
    if sess is None:
        return False
    await db.delete(sess)
    await db.commit()
    return True


async def revoke_all_sessions(db: AsyncSession, user_id: str) -> int:
    """Bulk-delete every active session for a user (e.g. password change /
    "log out everywhere" button). Returns the count removed."""
    rows = (
        await db.execute(select(Session).where(Session.user_id == user_id))
    ).scalars().all()
    count = 0
    for s in rows:
        await db.delete(s)
        count += 1
    if count:
        await db.commit()
    return count


# ---------------------------------------------------------------------------
# Token extraction (header / query) — shared by all auth dependencies
# ---------------------------------------------------------------------------


def _extract_bearer(authorization: Optional[str]) -> Optional[str]:
    """Pull the bearer token out of an ``Authorization`` header value."""
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def _request_token(
    authorization: Optional[str],
    x_auth_token: Optional[str],
    token_qs: Optional[str],
) -> Optional[str]:
    """First-non-empty source: ``Authorization: Bearer ...`` →
    ``X-Auth-Token`` header → ``?token=`` query string. The query-string
    fallback exists so ``EventSource`` (which can't set headers) can
    still authenticate the SSE stream."""
    return _extract_bearer(authorization) or x_auth_token or token_qs or None


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------


async def get_current_user(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_auth_token: Optional[str] = Header(default=None, alias="X-Auth-Token"),
    token_qs: Optional[str] = Query(default=None, alias="token"),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """Return the authenticated user, or ``None`` if no session matched.

    Does NOT raise — that's the job of :func:`require_user`. Splitting it
    that way lets routes that gracefully degrade (e.g. the public share
    endpoint) inspect ``user is None`` without writing try/except.

    Token lookup also bumps ``last_used_at`` for "active sessions" UI.
    """
    token = _request_token(authorization, x_auth_token, token_qs)
    if not token:
        return None

    # Skip the legacy shared-secret value early — that's not a session
    # token and looking it up wastes a round-trip.
    legacy = (get_settings().auth_token or "").strip()
    if legacy and token == legacy:
        return None

    sess = await db.get(Session, token)
    if sess is None:
        return None

    user = await db.get(User, sess.user_id)
    if user is None or not user.is_active:
        return None

    # Touch last_used_at lazily; we don't want every request to commit a
    # write, so only update when at least 60 s elapsed.
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    last = sess.last_used_at
    if last is None or (now - last.replace(tzinfo=timezone.utc) if last.tzinfo is None else now - last).total_seconds() > 60:
        sess.last_used_at = now
        try:
            await db.commit()
        except Exception:  # noqa: BLE001
            await db.rollback()  # non-fatal; just lose the touch
    request.state.session = sess
    return user


async def require_user(
    user: Optional[User] = Depends(get_current_user),
) -> User:
    """Hard requirement: rejects with 401 when no session matched."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或会话已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def current_user_or_legacy(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_auth_token: Optional[str] = Header(default=None, alias="X-Auth-Token"),
    token_qs: Optional[str] = Query(default=None, alias="token"),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """Accept either a session OR the legacy shared secret.

    - With session  → returns ``User``.
    - With legacy   → returns ``None`` (caller should treat as "no
      ownership filter, single-tenant mode").
    - With neither, AND legacy is configured → 401.
    - With neither, AND legacy is NOT configured → 401 (multi-tenant
      mode requires a real account).
    """
    user = await get_current_user(
        request, authorization, x_auth_token, token_qs, db
    )
    if user is not None:
        return user

    legacy = (get_settings().auth_token or "").strip()
    if not legacy:
        # Multi-tenant mode (no shared secret) — must have a real session.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或会话已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Legacy mode: shared-secret token must match.
    provided = _request_token(authorization, x_auth_token, token_qs)
    if (provided or "") != legacy:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未授权：请使用账号登录或提供 X-Auth-Token",
        )
    return None  # legacy single-tenant request — no owner filter
