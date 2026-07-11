"""Unit tests for pipeline.register_running / cancel_task lifecycle.

These don't run the real pipeline (which requires DeepSeek + DB) — they
just verify the bookkeeping primitives that the cancel endpoint relies
on, since that's the part most likely to drift.
"""

from __future__ import annotations

import asyncio

import pytest

from app import pipeline
from app.pipeline import _running_tasks, cancel_task, register_running


@pytest.fixture(autouse=True)
def _clear_registry():
    pipeline._running_tasks.clear()
    yield
    pipeline._running_tasks.clear()


async def test_register_then_cancel():
    """A registered task should be cancellable by id, and the registry
    should auto-clean once the task observes the cancellation."""
    started = asyncio.Event()

    async def long_running():
        started.set()
        await asyncio.sleep(60)

    t = asyncio.create_task(long_running())
    register_running("task-A", t)
    await started.wait()
    assert "task-A" in _running_tasks

    assert cancel_task("task-A") is True
    with pytest.raises(asyncio.CancelledError):
        await t
    # done callback fires after the await yields control back; let the
    # event loop process it before asserting cleanup.
    await asyncio.sleep(0)
    assert "task-A" not in _running_tasks


async def test_cancel_unknown_returns_false():
    assert cancel_task("does-not-exist") is False


async def test_cancel_already_finished_returns_false():
    async def quick():
        return 42

    t = asyncio.create_task(quick())
    register_running("task-B", t)
    await t
    # The done-callback removes the entry; the contract is "no live task
    # to cancel" -> False, regardless of whether the entry survives.
    assert cancel_task("task-B") is False
