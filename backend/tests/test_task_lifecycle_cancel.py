"""Regression tests for the rerun / delete -> cancel-old-pipeline contract.

We don't run the real DeepSeek pipeline (it would need network + API key).
Instead we register a long-running asyncio.Task under the same task_id the
HTTP handler is about to operate on, then call the handler and assert the
task got cancelled.

Both ``rerun_task`` and ``delete_task`` previously left the old pipeline
running, which (a) burned API credits and (b) caused the new pipeline to
race with the old one on the same DB row. These tests guard against that.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import pipeline as pipeline_mod
from app.db import Base
from app.models import Task
from app.pipeline import _running_tasks, register_running
from app.routers.tasks import delete_task, rerun_task


@pytest.fixture
async def db_session(monkeypatch):
    """Spin up an in-memory SQLite DB for each test, with the schema created.

    We monkey-patch the ``SessionLocal`` used by tasks.py / pipeline.py so
    the handler's commits land in our isolated engine rather than the
    real one.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Patch any module that imported SessionLocal at import time.
    monkeypatch.setattr(pipeline_mod, "SessionLocal", SessionLocal)

    async with SessionLocal() as session:
        yield session

    await engine.dispose()


@pytest.fixture(autouse=True)
def _clear_registry():
    _running_tasks.clear()
    yield
    _running_tasks.clear()


async def _seed_task(session, **overrides) -> Task:
    fields: dict = {
        "filename": "t.txt",
        "file_type": "text",
        "original_text": "hello world long enough to rerun on",
        "status": "processing",
    }
    fields.update(overrides)
    t = Task(**fields)
    session.add(t)
    await session.commit()
    await session.refresh(t)
    return t


async def _register_long_running(task_id: str) -> asyncio.Task:
    started = asyncio.Event()

    async def long_running() -> None:
        started.set()
        await asyncio.sleep(60)

    t = asyncio.create_task(long_running())
    register_running(task_id, t)
    await started.wait()
    return t


async def test_rerun_cancels_in_flight_pipeline(db_session):
    """rerun_task on a task whose pipeline is still running must cancel it
    so the new pipeline doesn't race the old one on the same row."""
    task = await _seed_task(db_session)
    old = await _register_long_running(task.id)
    assert task.id in _running_tasks

    # rerun_task spawns a *new* pipeline asyncio.Task; we can't actually run
    # it (no DeepSeek key). We swallow it immediately by patching out
    # ``run_pipeline`` to a no-op coroutine before the call.
    import app.routers.tasks as tasks_mod

    async def _noop(_id: str, **_kw) -> None:
        return None

    original_run = tasks_mod.run_pipeline
    tasks_mod.run_pipeline = _noop  # type: ignore[assignment]
    try:
        resp = await rerun_task(task.id, db=db_session, user=None)
    finally:
        tasks_mod.run_pipeline = original_run  # type: ignore[assignment]

    # Old pipeline should have observed the cancellation.
    with pytest.raises(asyncio.CancelledError):
        await old

    # And the response reports the freshly-pending task.
    assert resp.id == task.id
    assert resp.status == "pending"


async def test_delete_cancels_in_flight_pipeline(db_session):
    """delete_task must cancel the running pipeline before deleting the row;
    otherwise the pipeline keeps writing to a deleted row and burns credits."""
    task = await _seed_task(db_session)
    old = await _register_long_running(task.id)

    await delete_task(task.id, db=db_session, user=None)

    with pytest.raises(asyncio.CancelledError):
        await old

    # Row should be gone.
    rows = (await db_session.execute(select(Task))).scalars().all()
    assert all(r.id != task.id for r in rows)


async def test_rerun_no_running_pipeline_is_noop(db_session):
    """rerun_task on a task with no in-flight pipeline must still succeed
    (cancel is best-effort)."""
    task = await _seed_task(db_session, status="done")

    import app.routers.tasks as tasks_mod

    async def _noop(_id: str, **_kw) -> None:
        return None

    original_run = tasks_mod.run_pipeline
    tasks_mod.run_pipeline = _noop  # type: ignore[assignment]
    try:
        resp = await rerun_task(task.id, db=db_session, user=None)
    finally:
        tasks_mod.run_pipeline = original_run  # type: ignore[assignment]

    assert resp.status == "pending"


async def test_rerun_preserves_user_perspective(db_session):
    """Regression: clicking "我是这一方" then "用此视角重写" used to silently
    fall back to neutral mode because rerun_task wiped result_contract
    *before* the pipeline could read which party the user identified with.

    The fix stashes ``_pending_user_role`` in the reset result_contract; the
    pipeline (see _run_contract_review) reads that sentinel. This test locks
    in the upstream contract: after a contract_review rerun, the sentinel
    must be present and carry both role and name (the latter is used as a
    fallback when the LLM relabels roles between regenerations).
    """
    task = await _seed_task(
        db_session,
        status="done",
        result_contract={
            "overview": {
                "parties": [
                    {"role": "甲方", "name": "X 公司", "is_user": False},
                    {"role": "乙方", "name": "李四", "is_user": True},
                ],
            },
            "clauses": [{"clause_id": "c1"}],
            "summary": "old summary",
        },
    )

    import app.routers.tasks as tasks_mod

    async def _noop(_id: str, **_kw) -> None:
        return None

    original_run = tasks_mod.run_pipeline
    tasks_mod.run_pipeline = _noop  # type: ignore[assignment]
    try:
        await rerun_task(task.id, stage="contract_review", db=db_session, user=None)
    finally:
        tasks_mod.run_pipeline = original_run  # type: ignore[assignment]

    await db_session.refresh(task)
    # Sentinel must survive the wipe; old clauses / summary must be gone.
    assert task.result_contract == {
        "_pending_user_role": {"role": "乙方", "name": "李四"},
    }


async def test_rerun_without_perspective_clears_result_contract(db_session):
    """A task with no user-chosen perspective must still have its
    result_contract fully cleared on rerun (no spurious sentinel)."""
    task = await _seed_task(
        db_session,
        status="done",
        result_contract={
            "overview": {"parties": [{"role": "甲方", "name": "X"}]},
            "summary": "old",
        },
    )

    import app.routers.tasks as tasks_mod

    async def _noop(_id: str, **_kw) -> None:
        return None

    original_run = tasks_mod.run_pipeline
    tasks_mod.run_pipeline = _noop  # type: ignore[assignment]
    try:
        await rerun_task(task.id, stage="contract_review", db=db_session, user=None)
    finally:
        tasks_mod.run_pipeline = original_run  # type: ignore[assignment]

    await db_session.refresh(task)
    assert task.result_contract == {}
