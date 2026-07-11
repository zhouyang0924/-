"""Public read-only share endpoint.

Crucially, this router is **not** protected by ``verify_token`` —
sharing's whole point is to expose results to people who don't have the
shared secret. The share token itself acts as the bearer credential.

Mounted at ``/api/share/{token}`` from ``main.py``. We deliberately
return a slimmed-down payload (``SharedTask``) that omits the original
text and any error messages.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import Task
from ..schemas import SharedTask

router = APIRouter(prefix="/api/share", tags=["share"])


@router.get("/{token}", response_model=SharedTask)
async def get_shared_task(
    token: str, db: AsyncSession = Depends(get_db)
) -> SharedTask:
    """Fetch a publicly-shared task by its token. 404 if revoked / unknown.

    The returned :class:`SharedTask` deliberately omits ``original_text``
    so a shared link can't be used to leak the raw contract content —
    only the structured analysis is exposed.
    """
    if not token or len(token) > 64:
        raise HTTPException(status_code=404, detail="分享链接无效")
    stmt = select(Task).where(Task.share_token == token)
    task = (await db.execute(stmt)).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="分享链接已失效")
    contract = task.result_contract or {}
    overview = contract.get("overview") if isinstance(contract.get("overview"), dict) else {}
    has_review = bool(contract.get("clauses") or contract.get("summary") or overview)
    return SharedTask(
        id=task.id,
        filename=task.filename,
        file_type=task.file_type,
        created_at=task.created_at,
        contract_type=task.contract_type,
        has_contract_review=has_review,
        risk_count_high=int(overview.get("risk_count_high") or 0),
        risk_count_medium=int(overview.get("risk_count_medium") or 0),
        missing_count=int(overview.get("missing_count") or 0),
        result_figures=task.result_figures or [],
        result_contract=contract,
    )
