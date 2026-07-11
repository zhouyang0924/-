"""Tests for the user-account system: password hashing, session tokens,
auth endpoints, and cross-user task isolation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from fastapi import HTTPException

from app.auth import (
    create_session,
    generate_session_token,
    hash_password,
    revoke_all_sessions,
    revoke_session,
    verify_password,
)
from app.db import Base
from app.models import Session, Task, User
from app.routers.auth import (
    change_password,
    login,
    logout,
    logout_all,
    me,
    register,
)
from app.routers.tasks import (
    create_task,
    delete_task,
    get_task,
    list_tasks,
    list_tasks_paged,
)
from app.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def db_session():
    """In-memory SQLite per test, schema created. Auth tests don't need to
    monkeypatch pipeline.SessionLocal because none of the auth handlers
    spawn pipeline tasks."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with SessionLocal() as session:
        yield session
    await engine.dispose()


def _fake_request(ua: str = "pytest-ua/1.0"):
    """Minimal Request stand-in for handlers that pull headers via
    ``request.headers``. The auth handlers only ever read ``user-agent``
    and write to ``request.state``, so a SimpleNamespace works fine."""
    return SimpleNamespace(
        headers={"user-agent": ua},
        state=SimpleNamespace(),
    )


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------


def test_hash_password_is_not_plaintext() -> None:
    h = hash_password("hunter2lol")
    assert h != "hunter2lol"
    assert h.startswith("$2"), "expected bcrypt prefix"
    assert verify_password("hunter2lol", h)


def test_verify_password_rejects_wrong_password() -> None:
    h = hash_password("correct horse")
    assert not verify_password("battery staple", h)


def test_verify_password_handles_blank_hash() -> None:
    """Defensive: a corrupt DB row mustn't crash the login flow."""
    assert verify_password("anything", "") is False
    assert verify_password("anything", "not-a-bcrypt-hash") is False


def test_generate_session_token_uniqueness() -> None:
    tokens = {generate_session_token() for _ in range(50)}
    assert len(tokens) == 50  # cryptographically random — collisions vanishingly rare


# ---------------------------------------------------------------------------
# Register / login round-trip
# ---------------------------------------------------------------------------


async def test_register_creates_user_and_session(db_session) -> None:
    resp = await register(
        RegisterRequest(
            email="alice@example.com",
            password="hunter2lol",
            display_name="Alice",
        ),
        request=_fake_request(),
        db=db_session,
    )
    assert resp.token  # non-empty session token
    assert resp.user.email == "alice@example.com"
    assert resp.user.display_name == "Alice"

    # User row exists with a hashed (not plaintext) password.
    rows = (await db_session.execute(select(User))).scalars().all()
    assert len(rows) == 1
    assert rows[0].hashed_password != "hunter2lol"
    assert verify_password("hunter2lol", rows[0].hashed_password)

    # Session row exists with that token.
    sess = await db_session.get(Session, resp.token)
    assert sess is not None
    assert sess.user_id == rows[0].id


async def test_register_normalises_email_case(db_session) -> None:
    """``ALICE@Example.COM`` and ``alice@example.com`` are the same account.
    Stored lowercase so login lookups don't have to be case-folded."""
    await register(
        RegisterRequest(email="ALICE@Example.COM", password="passw0rd"),
        request=_fake_request(),
        db=db_session,
    )
    user = (
        await db_session.execute(select(User).where(User.email == "alice@example.com"))
    ).scalar_one_or_none()
    assert user is not None


async def test_register_rejects_duplicate_email(db_session) -> None:
    await register(
        RegisterRequest(email="bob@example.com", password="password1"),
        request=_fake_request(),
        db=db_session,
    )
    with pytest.raises(HTTPException) as exc:
        await register(
            RegisterRequest(email="bob@example.com", password="password2"),
            request=_fake_request(),
            db=db_session,
        )
    assert exc.value.status_code == 409


async def test_register_rejects_short_password(db_session) -> None:
    with pytest.raises(HTTPException) as exc:
        await register(
            RegisterRequest(email="x@example.com", password="abc"),
            request=_fake_request(),
            db=db_session,
        )
    assert exc.value.status_code == 400


async def test_register_rejects_invalid_email(db_session) -> None:
    with pytest.raises(HTTPException) as exc:
        await register(
            RegisterRequest(email="not-an-email", password="goodpass1"),
            request=_fake_request(),
            db=db_session,
        )
    assert exc.value.status_code == 400


async def test_login_with_correct_password_returns_token(db_session) -> None:
    await register(
        RegisterRequest(email="carol@example.com", password="hunter2lol"),
        request=_fake_request(),
        db=db_session,
    )
    resp = await login(
        LoginRequest(email="carol@example.com", password="hunter2lol"),
        request=_fake_request(),
        db=db_session,
    )
    assert resp.token
    assert resp.user.email == "carol@example.com"


async def test_login_wrong_password_uses_generic_error(db_session) -> None:
    """Same error message as 'no such email' so attackers can't enumerate."""
    await register(
        RegisterRequest(email="dave@example.com", password="goodpass1"),
        request=_fake_request(),
        db=db_session,
    )
    with pytest.raises(HTTPException) as wrong_pw:
        await login(
            LoginRequest(email="dave@example.com", password="wrong-password"),
            request=_fake_request(),
            db=db_session,
        )
    with pytest.raises(HTTPException) as no_such:
        await login(
            LoginRequest(email="ghost@example.com", password="anything-here"),
            request=_fake_request(),
            db=db_session,
        )
    assert wrong_pw.value.status_code == 401
    assert no_such.value.status_code == 401
    assert wrong_pw.value.detail == no_such.value.detail


async def test_login_inactive_account_rejected(db_session) -> None:
    auth_resp = await register(
        RegisterRequest(email="eve@example.com", password="goodpass1"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth_resp.user.id)
    user.is_active = False
    await db_session.commit()
    with pytest.raises(HTTPException) as exc:
        await login(
            LoginRequest(email="eve@example.com", password="goodpass1"),
            request=_fake_request(),
            db=db_session,
        )
    assert exc.value.status_code == 403


# ---------------------------------------------------------------------------
# Logout / sessions
# ---------------------------------------------------------------------------


async def test_logout_revokes_only_current_session(db_session) -> None:
    auth = await register(
        RegisterRequest(email="frank@example.com", password="goodpass1"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth.user.id)
    # Create a second session (e.g. logged in from another device).
    other = await create_session(db_session, user, user_agent="other-device")

    request = _fake_request()
    request.state.session = await db_session.get(Session, auth.token)

    await logout(request=request, user=user, db=db_session)

    # Current session gone, other session survives.
    assert await db_session.get(Session, auth.token) is None
    assert await db_session.get(Session, other.token) is not None


async def test_logout_all_revokes_every_session(db_session) -> None:
    auth = await register(
        RegisterRequest(email="grace@example.com", password="goodpass1"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth.user.id)
    await create_session(db_session, user)
    await create_session(db_session, user)

    await logout_all(user=user, db=db_session)

    rows = (
        await db_session.execute(select(Session).where(Session.user_id == user.id))
    ).scalars().all()
    assert rows == []


async def test_revoke_session_helper_returns_false_for_unknown_token(db_session) -> None:
    assert await revoke_session(db_session, "no-such-token") is False


# ---------------------------------------------------------------------------
# /me + change-password
# ---------------------------------------------------------------------------


async def test_me_returns_authenticated_user(db_session) -> None:
    auth = await register(
        RegisterRequest(email="henry@example.com", password="goodpass1", display_name="H"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth.user.id)
    out = await me(user=user)
    assert out.email == "henry@example.com"
    assert out.display_name == "H"


async def test_change_password_requires_old_password(db_session) -> None:
    auth = await register(
        RegisterRequest(email="ian@example.com", password="oldgoodpass"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth.user.id)
    with pytest.raises(HTTPException) as exc:
        await change_password(
            ChangePasswordRequest(old_password="WRONG", new_password="newgoodpass"),
            user=user,
            db=db_session,
        )
    assert exc.value.status_code == 400


async def test_change_password_revokes_sessions(db_session) -> None:
    auth = await register(
        RegisterRequest(email="judy@example.com", password="oldgoodpass"),
        request=_fake_request(),
        db=db_session,
    )
    user = await db_session.get(User, auth.user.id)
    await change_password(
        ChangePasswordRequest(old_password="oldgoodpass", new_password="newgoodpass"),
        user=user,
        db=db_session,
    )
    # All sessions wiped (including the calling one — handler errs on the
    # safe side since it can't tell which session was the caller).
    rows = (
        await db_session.execute(select(Session).where(Session.user_id == user.id))
    ).scalars().all()
    assert rows == []
    # New password works for login.
    await login(
        LoginRequest(email="judy@example.com", password="newgoodpass"),
        request=_fake_request(),
        db=db_session,
    )


# ---------------------------------------------------------------------------
# Cross-user isolation — the whole point of P0-1
# ---------------------------------------------------------------------------


async def _make_user(db_session, email: str) -> User:
    auth = await register(
        RegisterRequest(email=email, password="goodpass1"),
        request=_fake_request(),
        db=db_session,
    )
    return await db_session.get(User, auth.user.id)


async def _make_task_for(db_session, user: User, filename: str = "x.txt") -> Task:
    """Create a finished task owned by ``user`` directly via the ORM —
    avoids hitting the upload pipeline + DeepSeek."""
    t = Task(
        filename=filename,
        file_type="text",
        original_text="hello",
        owner_id=user.id,
        status="done",
    )
    db_session.add(t)
    await db_session.commit()
    await db_session.refresh(t)
    return t


async def test_list_only_returns_calling_users_tasks(db_session) -> None:
    alice = await _make_user(db_session, "alice2@example.com")
    bob = await _make_user(db_session, "bob2@example.com")
    a_task = await _make_task_for(db_session, alice, filename="a.txt")
    b_task = await _make_task_for(db_session, bob, filename="b.txt")

    a_listed = await list_tasks(db=db_session, user=alice)
    a_ids = {t.id for t in a_listed}
    assert a_task.id in a_ids
    assert b_task.id not in a_ids


async def test_list_paged_filters_by_owner(db_session) -> None:
    alice = await _make_user(db_session, "alice3@example.com")
    bob = await _make_user(db_session, "bob3@example.com")
    await _make_task_for(db_session, alice)
    await _make_task_for(db_session, bob)
    await _make_task_for(db_session, bob)

    a_page = await list_tasks_paged(db=db_session, user=alice)
    b_page = await list_tasks_paged(db=db_session, user=bob)
    assert a_page.total == 1
    assert b_page.total == 2


async def test_get_task_404s_across_users(db_session) -> None:
    alice = await _make_user(db_session, "alice4@example.com")
    bob = await _make_user(db_session, "bob4@example.com")
    a_task = await _make_task_for(db_session, alice)

    # Bob cannot see Alice's task — and the error is 404, not 403, so
    # task ids can't be enumerated.
    with pytest.raises(HTTPException) as exc:
        await get_task(a_task.id, db=db_session, user=bob)
    assert exc.value.status_code == 404


async def test_delete_task_404s_across_users(db_session) -> None:
    alice = await _make_user(db_session, "alice5@example.com")
    bob = await _make_user(db_session, "bob5@example.com")
    a_task = await _make_task_for(db_session, alice)

    with pytest.raises(HTTPException) as exc:
        await delete_task(a_task.id, db=db_session, user=bob)
    assert exc.value.status_code == 404
    # Task still exists.
    assert await db_session.get(Task, a_task.id) is not None


async def test_legacy_mode_sees_all_tasks(db_session) -> None:
    """When ``user`` is None (legacy AUTH_TOKEN backdoor in single-tenant
    deploys), ownership filtering is disabled — same behaviour as before
    the user system landed."""
    alice = await _make_user(db_session, "alice6@example.com")
    bob = await _make_user(db_session, "bob6@example.com")
    await _make_task_for(db_session, alice)
    await _make_task_for(db_session, bob)
    # Plus an owner-less legacy task.
    legacy = Task(filename="legacy.txt", file_type="text", original_text="x", status="done")
    db_session.add(legacy)
    await db_session.commit()

    everything = await list_tasks(db=db_session, user=None)
    assert len(everything) == 3


async def test_revoke_all_sessions_returns_zero_for_no_sessions(db_session) -> None:
    """Idempotent helper: calling ``revoke_all_sessions`` on a brand-new
    user (no sessions yet) returns zero, doesn't raise."""
    user = User(
        email="kate@example.com",
        hashed_password=hash_password("goodpass1"),
    )
    db_session.add(user)
    await db_session.commit()
    n = await revoke_all_sessions(db_session, user.id)
    assert n == 0
