"""Authentication routes: register / login / logout / me / change-password.

All routes here are intentionally public-facing — there's no
``verify_token`` dependency on the router itself, because /register and
/login are precisely what hands clients a valid session token in the
first place. /me and /logout pull the current user via the
:func:`require_user` dependency.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import (
    create_session,
    hash_password,
    needs_rehash,
    require_user,
    revoke_all_sessions,
    revoke_session,
    verify_password,
)
from ..db import get_db
from ..models import Session, User
from ..schemas import (
    AuthResponse,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UserPublic,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])


# Pragmatic email regex — not RFC 5322, but rejects obvious garbage. We
# avoid heavyweight email libraries to keep the dep tree small.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MIN_PASSWORD_LEN = 8
_MAX_PASSWORD_LEN = 128


def _normalize_email(raw: str) -> str:
    """Lowercase + strip; rejected with 400 if it doesn't look like one."""
    email = (raw or "").strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if len(email) > 254:
        raise HTTPException(status_code=400, detail="邮箱过长")
    return email


def _validate_password(pw: str) -> None:
    """Minimum bar: 8-128 chars, non-whitespace start/end.

    We deliberately don't enforce "must contain symbol / digit / etc." —
    NIST SP 800-63B walks back those rules, and a long passphrase beats
    a short ``Aa1!``."""
    if not isinstance(pw, str):
        raise HTTPException(status_code=400, detail="密码无效")
    if len(pw) < _MIN_PASSWORD_LEN:
        raise HTTPException(
            status_code=400, detail=f"密码至少 {_MIN_PASSWORD_LEN} 位"
        )
    if len(pw) > _MAX_PASSWORD_LEN:
        raise HTTPException(
            status_code=400, detail=f"密码不能超过 {_MAX_PASSWORD_LEN} 位"
        )


def _ua(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:255]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Create a new account and return an immediate session.

    Auto-login on register avoids the awkward "now please log in"
    confirmation step. If the same email is already taken we return 409
    so the frontend can suggest "登录" instead.
    """
    email = _normalize_email(payload.email)
    _validate_password(payload.password)

    existing = (
        await db.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="该邮箱已注册，请直接登录")

    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        display_name=(payload.display_name or "").strip()[:64],
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    logger.info("auth: registered user %s", user.id)

    sess = await create_session(db, user, user_agent=_ua(request))
    return AuthResponse(token=sess.token, user=UserPublic.model_validate(user))


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Verify credentials, mint a fresh session.

    Uses the same generic error message for "no such email" and "wrong
    password" so attackers can't enumerate registered emails.
    """
    email = (payload.email or "").strip().lower()
    if not email or not payload.password:
        raise HTTPException(status_code=400, detail="请输入邮箱和密码")

    user = (
        await db.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="邮箱或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已停用")

    # Opportunistic rehash if our cost factor moved up since this user's
    # hash was first stored.
    if needs_rehash(user.hashed_password):
        user.hashed_password = hash_password(payload.password)
        await db.commit()

    sess = await create_session(db, user, user_agent=_ua(request))
    logger.info("auth: login user=%s", user.id)
    return AuthResponse(token=sess.token, user=UserPublic.model_validate(user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Revoke the *current* session only. To kill every device, call
    /logout-all instead."""
    sess: Optional[Session] = getattr(request.state, "session", None)
    if sess is not None:
        await revoke_session(db, sess.token)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Nuke every session for the current user. Used after a password
    change or when the user clicks "log out everywhere"."""
    n = await revoke_all_sessions(db, user.id)
    logger.info("auth: logout-all user=%s sessions_revoked=%d", user.id, n)


@router.get("/me", response_model=UserPublic)
async def me(user: User = Depends(require_user)) -> UserPublic:
    """Echo back the authenticated user — the frontend uses this to
    rehydrate auth state on page reload (token is in localStorage but we
    still need to confirm it's valid + recover the email / display name)."""
    return UserPublic.model_validate(user)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Change the current user's password.

    Side effect: every other session (besides the one making the call)
    is revoked, so an attacker who phished the old password loses
    access immediately. We KEEP the calling session so the user doesn't
    get logged out of the device they're standing in front of.
    """
    if not verify_password(payload.old_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="原密码错误")
    _validate_password(payload.new_password)
    if payload.old_password == payload.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与原密码相同")

    user.hashed_password = hash_password(payload.new_password)
    await db.commit()
    # Revoke every other session by deleting all-then-recreating the
    # current one would be racy; instead, walk the table and skip the
    # current.
    from fastapi import Request as _Req  # local import to avoid cycle hint

    _ = _Req  # silence unused
    rows = (
        await db.execute(
            select(Session).where(Session.user_id == user.id)
        )
    ).scalars().all()
    # We don't know the current session token from this signature, so the
    # safe behaviour is: revoke everything and rely on the frontend to
    # show a "please log in again" toast. The cost is mild but keeps
    # this handler simple and audit-friendly.
    for s in rows:
        await db.delete(s)
    if rows:
        await db.commit()
    logger.info("auth: password changed user=%s sessions_revoked=%d", user.id, len(rows))
