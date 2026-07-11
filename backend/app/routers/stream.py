from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncGenerator, Optional

from fastapi import APIRouter, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from fastapi import Depends

from ..auth import current_user_or_legacy
from ..db import SessionLocal
from ..models import Task, User
from ..pipeline import subscribe, unsubscribe
from ..schemas import _public_result_contract

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/tasks",
    tags=["stream"],
    dependencies=[Depends(current_user_or_legacy)],
)


async def _event_stream(task_id: str, request: Request) -> AsyncGenerator[dict, None]:
    # First, replay current snapshot so reconnects/late subscribers get state.
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if not task:
            return
        snapshot = {
            "event": "snapshot",
            "status": task.status,
            "task_id": task.id,
            "result_contract": _public_result_contract(task.result_contract),
            "result_figures": task.result_figures,
            "error_msg": task.error_msg,
        }
    yield {"event": "snapshot", "data": json.dumps(snapshot, ensure_ascii=False)}

    # All terminal statuses short-circuit the subscribe loop. Without
    # ``cancelled`` here, viewing a cancelled task's stream would idle
    # until the 15s ping or client disconnect.
    if snapshot["status"] in {"done", "failed", "cancelled"}:
        yield {"event": "end", "data": "{}"}
        return

    queue = subscribe(task_id)
    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                # Heartbeat to keep the connection alive through proxies
                yield {"event": "ping", "data": "{}"}
                continue
            yield {
                "event": msg.get("event", "message"),
                "data": json.dumps(msg, ensure_ascii=False),
            }
            if msg.get("event") == "end":
                break
    finally:
        unsubscribe(task_id, queue)


@router.get("/{task_id}/stream")
async def stream_task(
    task_id: str,
    request: Request,
    user: Optional[User] = Depends(current_user_or_legacy),
):
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        # 404 (not 403) on cross-user access — same anti-enumeration
        # behaviour as the rest of the task routes.
        if user is not None and task.owner_id != user.id:
            raise HTTPException(status_code=404, detail="任务不存在")
    return EventSourceResponse(_event_stream(task_id, request))
