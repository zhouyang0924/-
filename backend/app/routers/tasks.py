"""Task CRUD + ad-hoc operations.

Endpoints
---------
POST   /api/tasks                   create task from file or text
GET    /api/tasks?limit=N           list briefs
GET    /api/tasks/{id}              full detail
DELETE /api/tasks/{id}              hard delete + cleanup
POST   /api/tasks/{id}/rerun        re-run the pipeline on the same input
POST   /api/tasks/{id}/ask          ad-hoc Q&A on the contract text
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user_or_legacy
from ..config import get_settings
from ..db import get_db
from ..exports import build_docx_report, build_pdf_report
from ..extract import detect_file_type_by_magic, extract_text, is_supported
from ..llm import get_llm
from ..models import Task, User
from ..pipeline import cancel_task as cancel_pipeline_task, register_running, run_pipeline
from ..schemas import (
    CreateTaskResponse,
    ShareInfo,
    TaskBrief,
    TaskDetail,
    _public_result_contract,
)
from ..security import enforce_ask_rate_limit


# ---------------------------------------------------------------------------
# Ownership helpers
# ---------------------------------------------------------------------------


def _authorize_task(task: Task, user: Optional[User]) -> None:
    """Raise 404 if ``user`` doesn't own ``task``.

    We deliberately use 404 (not 403) so attackers can't enumerate task
    ids by status code. Legacy mode (``user is None``) bypasses the
    check — that path is gated by ``current_user_or_legacy`` so it's
    only reachable when the deployment explicitly opted into the
    shared-secret backdoor.
    """
    if user is None:
        return
    if task.owner_id != user.id:
        raise HTTPException(status_code=404, detail="任务不存在")


def _owner_filter(stmt, user: Optional[User]):
    """Append ``WHERE owner_id = <user.id>`` to a select() when a user is
    authenticated. No-op in legacy mode."""
    if user is None:
        return stmt
    return stmt.where(Task.owner_id == user.id)


def _hash_text(text: str) -> str:
    """SHA-256 hash of cleaned extracted text — used for upload dedup."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_user_party_hint(result_contract: dict | None) -> dict | None:
    """Return ``{"role": ..., "name": ...}`` for the party marked ``is_user``.

    Used by the rerun handler to carry the user-chosen perspective across
    a contract_review rerun (which otherwise wipes ``result_contract`` and
    loses the choice). Carries both role and name so the analyzer can fall
    back to name matching when the regenerated overview labels the same
    party with a different role string (e.g. "甲方" → "出租方").

    Returns ``None`` if no perspective is set or recoverable.
    """
    if not result_contract:
        return None
    # Honour an existing sentinel if the task is mid-rerun.
    sentinel = result_contract.get("_pending_user_role")
    if isinstance(sentinel, dict):
        role = (sentinel.get("role") or "").strip()
        name = (sentinel.get("name") or "").strip()
        if role or name:
            return {"role": role, "name": name}
    elif isinstance(sentinel, str) and sentinel.strip():
        # Legacy sentinel shape (string-only) — still respect it.
        return {"role": sentinel.strip(), "name": ""}
    overview = result_contract.get("overview") or {}
    for p in overview.get("parties") or []:
        if isinstance(p, dict) and p.get("is_user"):
            role = (p.get("role") or "").strip()
            name = (p.get("name") or "").strip()
            if role or name:
                return {"role": role, "name": name}
    return None


async def _find_existing_done_task(
    db: AsyncSession,
    content_hash: str,
    user: Optional[User] = None,
) -> Optional[Task]:
    """Return the most recent successful task with the same content hash, if any.

    Dedup is scoped per-user — uploading the same contract under two
    different accounts must produce two separate tasks (each user owns
    their own copy). In legacy mode (``user is None``) we fall back to
    the global pool, matching pre-account behaviour.
    """
    if not content_hash:
        return None
    stmt = (
        select(Task)
        .where(Task.content_hash == content_hash, Task.status == "done")
        .order_by(Task.created_at.desc())
        .limit(1)
    )
    if user is not None:
        stmt = stmt.where(Task.owner_id == user.id)
    return (await db.execute(stmt)).scalar_one_or_none()


logger = logging.getLogger(__name__)
# All routes go through ``current_user_or_legacy`` at the router level:
# - real session ⇒ authenticated user (FastAPI caches the dep, so each
#   handler can re-request it as a parameter without a second DB hit);
# - legacy AUTH_TOKEN match ⇒ no user (single-tenant / dev / smoke);
# - neither ⇒ 401, request never reaches the handler.
router = APIRouter(
    prefix="/api/tasks",
    tags=["tasks"],
    dependencies=[Depends(current_user_or_legacy)],
)


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@router.post("", response_model=CreateTaskResponse)
async def create_task(
    file: Optional[UploadFile] = File(default=None),
    text: Optional[str] = Form(default=None),
    force: bool = Form(default=False),
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> CreateTaskResponse:
    """Create a new analysis task from an uploaded file or pasted text.

    If the cleaned text content matches a previously *completed* task
    (same sha256), we return that task's id with ``deduped=True`` instead
    of burning API budget twice. Pass ``force=true`` to bypass dedup.
    """
    settings = get_settings()
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    if file is None and not (text and text.strip()):
        raise HTTPException(status_code=400, detail="请上传文件或粘贴文本")

    # ----- 1. Pull bytes / text and extract -----------------------------
    raw: Optional[bytes] = None
    if file is not None:
        raw = await file.read()
        if len(raw) == 0:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(raw) > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail=f"文件超过 {settings.max_upload_mb} MB 上限",
            )
        if not is_supported(file.filename or ""):
            raise HTTPException(
                status_code=400,
                detail="不支持的文件类型 (支持 PDF/DOCX/PNG/JPG/TIFF/TXT)",
            )
        # ``extract_text`` is fully synchronous (PyMuPDF / pdfplumber / OCR);
        # running it inline would block the event loop while a large PDF
        # parses. Offload it to a worker thread so other requests / SSE
        # connections keep flowing.
        try:
            ftype, extracted = await asyncio.to_thread(
                extract_text, file.filename or "uploaded", raw
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("extract failed")
            raise HTTPException(status_code=400, detail=f"文本提取失败: {exc}") from exc

        if not extracted.strip():
            raise HTTPException(status_code=400, detail="未能从文件中提取到任何文本")
        filename = file.filename or "uploaded"
    else:
        assert text is not None
        extracted = text.strip()
        ftype = "text"
        filename = "pasted-text.txt"

    # ----- 2. Dedup against the most recent *done* task ------------------
    content_hash = _hash_text(extracted)
    if not force:
        existing = await _find_existing_done_task(db, content_hash, user=user)
        if existing is not None:
            logger.info(
                "dedup hit: reusing task %s for upload %s (hash=%s)",
                existing.id, filename, content_hash[:12],
            )
            return CreateTaskResponse(
                id=existing.id, status=existing.status, deduped=True
            )

    # ----- 3. Persist new task + raw upload, kick off pipeline -----------
    task = Task(
        filename=filename,
        file_type=ftype,
        original_text=extracted,
        content_hash=content_hash,
        owner_id=user.id if user is not None else None,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)

    if raw is not None and file is not None:
        suffix = Path(file.filename or "").suffix.lower() or ".bin"
        try:
            (upload_dir / f"{task.id}{suffix}").write_bytes(raw)
        except OSError:
            logger.warning("failed to persist raw upload for task %s", task.id)

    pipeline_task = asyncio.create_task(run_pipeline(task.id))
    register_running(task.id, pipeline_task)
    return CreateTaskResponse(id=task.id, status=task.status)


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def _task_to_brief(t: Task) -> TaskBrief:
    """Compute the lightweight presence flags shown in the history list."""
    contract = t.result_contract or {}
    overview = contract.get("overview") if isinstance(contract.get("overview"), dict) else {}
    has_review = bool(contract.get("clauses") or contract.get("summary") or overview)
    return TaskBrief(
        id=t.id,
        filename=t.filename,
        file_type=t.file_type,
        status=t.status,
        created_at=t.created_at,
        updated_at=t.updated_at,
        contract_type=t.contract_type,
        has_contract_review=has_review,
        risk_count_high=int(overview.get("risk_count_high") or 0),
        risk_count_medium=int(overview.get("risk_count_medium") or 0),
        missing_count=int(overview.get("missing_count") or 0),
        tags=list(t.tags or []),
        starred=bool(t.starred),
    )


@router.get("", response_model=list[TaskBrief])
async def list_tasks(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> list[TaskBrief]:
    limit = max(1, min(limit, 500))
    stmt = _owner_filter(select(Task), user).order_by(Task.created_at.desc()).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()
    return [_task_to_brief(r) for r in rows]


# ---------------------------------------------------------------------------
# Paginated list with server-side filters — preferred by the history page
# when a user has accumulated hundreds of tasks.
# Must come *before* the /{task_id} catch-all so the literal path wins.
# ---------------------------------------------------------------------------


class PagedTasksResponse(BaseModel):
    items: list[TaskBrief]
    total: int
    offset: int
    limit: int


@router.get("/page", response_model=PagedTasksResponse)
async def list_tasks_paged(
    offset: int = 0,
    limit: int = 30,
    q: str | None = None,
    status: str | None = None,
    file_type: str | None = None,
    tag: str | None = None,
    starred: bool | None = None,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> PagedTasksResponse:
    """Server-side paginated + filtered task list.

    ``q`` is matched case-insensitively across filename, task id, original
    text, and the JSON-serialised contract review result. The other
    filters are exact equality. All filters are optional.

    Full-text search uses SQLite ``LIKE`` over a CAST'd JSON blob for
    ``result_contract`` — fast enough for tens of thousands of rows, and
    avoids the operational overhead of an FTS5 virtual table. Switch to
    FTS5 if the dataset grows past ~100k tasks.
    """
    offset = max(0, offset)
    limit = max(1, min(limit, 200))

    where: list = []  # type: ignore[var-annotated]
    if q:
        like = f"%{q.strip().lower()}%"
        # SQLite is case-insensitive on LIKE for ASCII by default but not
        # for upper-case input — be defensive with lower() on both sides.
        from sqlalchemy import cast, func, or_
        from sqlalchemy.types import Text

        where.append(
            or_(
                func.lower(Task.filename).like(like),
                func.lower(Task.id).like(like),
                func.lower(Task.original_text).like(like),
                # JSON column → cast to text so LIKE can scan it. Indexed
                # full-text search (FTS5) is the upgrade path here.
                func.lower(cast(Task.result_contract, Text)).like(like),
            )
        )
    if status:
        where.append(Task.status == status)
    if file_type:
        where.append(Task.file_type == file_type)
    if tag:
        # tags is a JSON array of strings; match the quoted form so
        # ``tag="foo"`` doesn't accidentally hit ``"foobar"``.
        from sqlalchemy import cast as _cast
        from sqlalchemy.types import Text as _Text

        where.append(
            _cast(Task.tags, _Text).like(f'%"{tag}"%')
        )
    if starred is not None:
        where.append(Task.starred == bool(starred))

    base = _owner_filter(select(Task), user)
    if where:
        base = base.where(*where)

    # Total count for the same filter set.
    from sqlalchemy import func as _func

    count_stmt = select(_func.count()).select_from(base.subquery())
    total = int((await db.execute(count_stmt)).scalar_one())

    page_stmt = (
        base.order_by(Task.created_at.desc()).offset(offset).limit(limit)
    )
    rows = (await db.execute(page_stmt)).scalars().all()
    return PagedTasksResponse(
        items=[_task_to_brief(r) for r in rows],
        total=total,
        offset=offset,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# Lightweight aggregate stats — for an admin / debug dashboard.
# Must come *before* the /{task_id} catch-all so the literal path wins.
# ---------------------------------------------------------------------------


class StatsResponse(BaseModel):
    total: int
    by_status: dict[str, int]
    avg_duration_ms_done: int | None
    last_completed_at: str | None


@router.get("/stats", response_model=StatsResponse)
async def task_stats(
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> StatsResponse:
    """Aggregate counts + average pipeline duration over all tasks owned
    by the calling user (or every task in legacy mode)."""
    rows = (
        await db.execute(_owner_filter(select(Task), user))
    ).scalars().all()
    by_status: dict[str, int] = {}
    durations_ms: list[int] = []
    last_completed: str | None = None
    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        prog = r.progress or {}
        d = prog.get("duration_ms")
        if r.status == "done" and isinstance(d, int):
            durations_ms.append(d)
        completed = prog.get("completed_at")
        if isinstance(completed, str):
            if last_completed is None or completed > last_completed:
                last_completed = completed
    avg = (
        int(sum(durations_ms) / len(durations_ms))
        if durations_ms
        else None
    )
    return StatsResponse(
        total=len(rows),
        by_status=by_status,
        avg_duration_ms_done=avg,
        last_completed_at=last_completed,
    )


# ---------------------------------------------------------------------------
# Tag / star endpoints — must be registered before the /{task_id} catch-all
# so the literal path segments win the route match.
# ---------------------------------------------------------------------------


class TagInfo(BaseModel):
    tag: str
    count: int


@router.get("/tags", response_model=list[TagInfo])
async def list_all_tags(
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> list[TagInfo]:
    """All distinct tags across the calling user's tasks, with usage
    counts (desc). Aggregating in Python is fine here because tag
    cardinality is naturally bounded — typically dozens, never
    thousands."""
    rows = (
        await db.execute(_owner_filter(select(Task.tags), user))
    ).scalars().all()
    counts: dict[str, int] = {}
    for tags in rows:
        for t in (tags or []):
            if not isinstance(t, str):
                continue
            t = t.strip()
            if not t:
                continue
            counts[t] = counts.get(t, 0) + 1
    return [
        TagInfo(tag=k, count=v)
        for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


class TagsUpdate(BaseModel):
    tags: list[str]


@router.patch("/{task_id}/tags", response_model=TaskBrief)
async def update_task_tags(
    task_id: str,
    payload: TagsUpdate,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> TaskBrief:
    """Replace a task's full tag list. Empty list clears all tags.

    Each tag is trimmed, capped at 32 chars, and de-duplicated; the list
    itself is capped at 12 entries to keep the UI tidy.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    cleaned: list[str] = []
    seen: set[str] = set()
    for t in payload.tags or []:
        if not isinstance(t, str):
            continue
        t = t.strip()[:32]
        if not t or t in seen:
            continue
        seen.add(t)
        cleaned.append(t)
        if len(cleaned) >= 12:
            break
    task.tags = cleaned
    await db.commit()
    await db.refresh(task)
    return _task_to_brief(task)


class StarUpdate(BaseModel):
    starred: bool


@router.patch("/{task_id}/star", response_model=TaskBrief)
async def update_task_star(
    task_id: str,
    payload: StarUpdate,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> TaskBrief:
    """Toggle a task's starred (favourite) flag."""
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    task.starred = bool(payload.starred)
    await db.commit()
    await db.refresh(task)
    return _task_to_brief(task)


class PerspectiveUpdate(BaseModel):
    # ``None`` clears the perspective (no party is the user). Otherwise the
    # 0-based index into ``result_contract.overview.parties`` for the party
    # the user identifies with.
    party_index: int | None


@router.patch("/{task_id}/perspective", response_model=TaskDetail)
async def update_task_perspective(
    task_id: str,
    payload: PerspectiveUpdate,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> TaskDetail:
    """Mark which contract party is the *user*.

    The summary letter is written in the second person, so knowing who
    "you" is changes everything. We persist the choice by flipping the
    ``is_user`` flag on the matching ``overview.parties[i]`` entry; a
    subsequent ``/rerun?stage=contract_review`` will pick the flag up
    and re-issue the analysis from the chosen party's perspective.

    Pass ``party_index = null`` to clear the perspective entirely.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)

    contract = dict(task.result_contract or {})
    overview = dict(contract.get("overview") or {})
    parties = list(overview.get("parties") or [])
    if not parties:
        raise HTTPException(
            status_code=400,
            detail="该任务尚未识别到合同当事人，无法标注身份",
        )

    idx = payload.party_index
    if idx is not None and not (0 <= idx < len(parties)):
        raise HTTPException(
            status_code=400,
            detail=f"party_index={idx} 越界，当事人共 {len(parties)} 位",
        )

    # Mutate a copy so SQLAlchemy's JSON change-detection picks it up.
    new_parties = []
    for i, p in enumerate(parties):
        if not isinstance(p, dict):
            new_parties.append(p)
            continue
        np = dict(p)
        np["is_user"] = (idx is not None and i == idx)
        new_parties.append(np)

    overview["parties"] = new_parties
    contract["overview"] = overview
    task.result_contract = contract
    await db.commit()
    await db.refresh(task)
    return TaskDetail.model_validate(task)


@router.post("/{task_id}/share", response_model=ShareInfo)
async def create_share(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> ShareInfo:
    """Create (or return the existing) public share token for this task."""
    import secrets

    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    if not task.share_token:
        # 32-byte URL-safe token ≈ 43 chars; fits comfortably in our 48-char
        # column. Cryptographically random to make link guessing infeasible.
        task.share_token = secrets.token_urlsafe(24)
        await db.commit()
        await db.refresh(task)
    return ShareInfo(share_token=task.share_token)


@router.delete("/{task_id}/share", response_model=ShareInfo)
async def revoke_share(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> ShareInfo:
    """Revoke the public share token, making the task private again."""
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    task.share_token = None
    await db.commit()
    return ShareInfo(share_token=None)


@router.get("/{task_id}", response_model=TaskDetail)
async def get_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> TaskDetail:
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    return TaskDetail.model_validate(task)


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Serve original uploaded file (for the split-pane PDF reader)
# ---------------------------------------------------------------------------


_MEDIA_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tiff": "image/tiff",
}


@router.get("/{task_id}/file")
async def get_task_file(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
):
    """Serve the raw uploaded contract file (PDF / DOCX / image / TXT)
    back to the frontend so the result page can render the original
    document side-by-side with the clause analysis.

    Files are persisted on upload as ``{upload_dir}/{task_id}{ext}``; this
    route simply looks up that file and streams it with the right
    content-type. ``inline`` content-disposition tells browsers to render
    the PDF in-place (e.g. inside an <iframe>) rather than prompt for
    download.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)

    settings = get_settings()
    upload_dir = Path(settings.upload_dir)
    matches = sorted(upload_dir.glob(f"{task_id}.*"))
    if not matches:
        raise HTTPException(status_code=404, detail="未找到原始文件 (可能为纯文本任务)")

    f = matches[0]
    media_type = _MEDIA_TYPES.get(f.suffix.lower(), "application/octet-stream")

    # HTTP headers must be latin-1 encodable; Chinese / non-ASCII filenames
    # need the RFC 5987 ``filename*=UTF-8''<percent-encoded>`` extension.
    # We also provide an ASCII fallback (the task id + extension) so legacy
    # clients can still pick *something* up.
    ascii_fallback = f"{task.id}{f.suffix.lower()}"
    encoded_name = quote(task.filename or ascii_fallback, safe="")
    disposition = (
        f"inline; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}"
    )

    return FileResponse(
        f,
        media_type=media_type,
        # ``inline`` so the browser renders PDFs in <iframe>, doesn't download
        headers={
            "Content-Disposition": disposition,
            # Hint to browsers / proxies that this is immutable for the task id
            "Cache-Control": "private, max-age=3600",
        },
    )


# ---------------------------------------------------------------------------
# Report exports — DOCX (editable, primary commercial deliverable) and PDF
# (read-only, for clients / archives). Both share a tight contract: only
# allowed once the task is ``done``; the public ``result_contract`` is
# scrubbed of internal sentinel keys before being handed to the exporter.
# ---------------------------------------------------------------------------


def _build_export_disposition(filename: str, ext: str) -> tuple[str, str]:
    """Compose ``(ascii_fallback, content_disposition)`` for a download.

    HTTP headers are latin-1; Chinese / non-ASCII characters in the
    user-supplied filename must go through RFC 5987 percent-encoding so
    Word / Acrobat / browsers can recover the real name. We always emit
    both forms (the ASCII task-id fallback + the UTF-8 encoded form) for
    maximum client compatibility.
    """
    safe_stem = (filename or "report").rsplit(".", 1)[0]
    download_name = f"{safe_stem}.{ext}"
    ascii_fallback = f"contract-review.{ext}"
    encoded = quote(download_name, safe="")
    disposition = (
        f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
    )
    return ascii_fallback, disposition


@router.get("/{task_id}/export/docx")
async def export_task_docx(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> Response:
    """Generate and return a Word report for a finished task.

    Rejected with 409 for tasks that aren't ``done`` yet — exporting a
    half-finished analysis would just hand the user a confusingly empty
    report. Generation runs in a worker thread because python-docx is
    fully synchronous and a complex contract can take 100-500 ms to
    build.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    if task.status != "done":
        raise HTTPException(
            status_code=409,
            detail=f"任务尚未完成（当前状态: {task.status}），无法导出报告",
        )

    public_rc = _public_result_contract(task.result_contract)
    payload = await asyncio.to_thread(build_docx_report, task, public_rc)
    _, disposition = _build_export_disposition(task.filename or task.id, "docx")
    return Response(
        content=payload,
        media_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
        headers={"Content-Disposition": disposition},
    )


@router.get("/{task_id}/export/pdf")
async def export_task_pdf(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> Response:
    """Generate and return a PDF report for a finished task.

    Same gating + threading model as the DOCX endpoint; ReportLab
    Platypus is synchronous and single-threaded internally.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    if task.status != "done":
        raise HTTPException(
            status_code=409,
            detail=f"任务尚未完成（当前状态: {task.status}），无法导出报告",
        )

    public_rc = _public_result_contract(task.result_contract)
    payload = await asyncio.to_thread(build_pdf_report, task, public_rc)
    _, disposition = _build_export_disposition(task.filename or task.id, "pdf")
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={"Content-Disposition": disposition},
    )


@router.get("/{task_id}/figures/{fig_name}")
async def get_figure(
    task_id: str,
    fig_name: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
):
    """Serve an extracted figure PNG for a task.

    Files live under ``{figures_dir}/{task_id}/{fig_name}``. We validate
    that the resolved path stays inside the figures directory to prevent
    path-traversal attacks.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)

    settings = get_settings()
    base = Path(settings.figures_dir).resolve()
    candidate = (base / task_id / fig_name).resolve()
    if not candidate.is_relative_to(base):
        raise HTTPException(status_code=400, detail="非法路径")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="图片不存在")

    return FileResponse(
        candidate,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
):
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)

    # Cancel any in-flight pipeline first so it doesn't keep burning DeepSeek
    # credits and writing to a row we're about to delete.
    cancel_pipeline_task(task_id)

    await db.delete(task)
    await db.commit()

    # Clean up the uploaded file (best-effort).
    settings = get_settings()
    upload_dir = Path(settings.upload_dir)
    for p in upload_dir.glob(f"{task_id}.*"):
        try:
            p.unlink()
        except OSError:
            pass

    # Clean up extracted figures directory (best-effort).
    import shutil
    figures_dir = Path(settings.figures_dir) / task_id
    if figures_dir.is_dir():
        try:
            shutil.rmtree(figures_dir)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Re-run
# ---------------------------------------------------------------------------


_VALID_RERUN_STAGES = {"figures", "contract_review", "figures_analysis"}


@router.post("/{task_id}/rerun", response_model=CreateTaskResponse)
async def rerun_task(
    task_id: str,
    stage: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> CreateTaskResponse:
    """Reset analysis results and re-run the pipeline on the same input text.

    Parameters
    ----------
    stage:
        Optional comma-separated whitelist of stages to re-run, e.g.
        ``?stage=translation``. When provided, only the listed stages'
        result columns are cleared and only those stages run — the other
        stages' cached output is preserved. Default (omitted) re-runs the
        full pipeline like before.

    Idempotent w.r.t. an already-running pipeline: if one is in flight, we
    cancel it first so two pipelines never race on the same row.
    """
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    if not (task.original_text or "").strip():
        raise HTTPException(status_code=400, detail="该任务没有可重跑的原始文本")

    # Parse + validate the stage filter
    stages_filter: tuple[str, ...] | None = None
    if stage:
        requested = [s.strip() for s in stage.split(",") if s.strip()]
        bad = [s for s in requested if s not in _VALID_RERUN_STAGES]
        if bad:
            raise HTTPException(
                status_code=400,
                detail=f"未知 stage: {bad}; 合法值: {sorted(_VALID_RERUN_STAGES)}",
            )
        if not requested:
            raise HTTPException(status_code=400, detail="stage 参数为空")
        stages_filter = tuple(requested)

    # Cancel any still-running pipeline before we wipe the row, otherwise
    # the old asyncio.Task would keep writing partial results back into a
    # row the new pipeline has just reset.
    cancel_pipeline_task(task_id)

    task.status = "pending"
    task.error_msg = ""
    task.progress = {}
    # Clear only the result columns owned by stages that are about to
    # re-run. Other stages' results stay so a "rerun figures only"
    # doesn't blank out the contract review the user just paid for.
    if stages_filter is None or "figures" in stages_filter:
        task.result_figures = []
    if stages_filter is None or "contract_review" in stages_filter:
        # Preserve the user-chosen perspective across the rerun so the
        # regenerated overview can re-mark the same party. We stash both
        # the role and the name in a sentinel dict so the analyzer can
        # fall back to name matching when the LLM relabels roles
        # (e.g. "甲方" → "出租方"). The analyzer writes the fresh overview
        # on top, overriding this key.
        pending_hint = _extract_user_party_hint(task.result_contract)
        task.result_contract = (
            {"_pending_user_role": pending_hint} if pending_hint else {}
        )
        task.contract_type = None
    # Backfill content_hash for legacy tasks created before dedup was added.
    if not task.content_hash:
        task.content_hash = _hash_text(task.original_text or "")
    await db.commit()
    await db.refresh(task)

    pipeline_task = asyncio.create_task(
        run_pipeline(task.id, stages=stages_filter)
    )
    register_running(task.id, pipeline_task)
    return CreateTaskResponse(id=task.id, status=task.status)


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------


@router.post("/{task_id}/cancel", response_model=CreateTaskResponse)
async def cancel_task_endpoint(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> CreateTaskResponse:
    """Ask the running pipeline for ``task_id`` to stop. Idempotent: if the
    pipeline already finished (done / failed) we 400 instead of silently
    overwriting the terminal status."""
    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    if task.status not in ("pending", "processing"):
        raise HTTPException(
            status_code=400,
            detail=f"任务当前状态 {task.status}，无需取消",
        )

    issued = cancel_pipeline_task(task_id)
    # Whether or not we found a live asyncio.Task, force-mark the DB row so
    # the user sees a terminal status. (The pipeline's own CancelledError
    # branch will also set this; the duplicate write is harmless.)
    task.status = "cancelled"
    if not task.error_msg:
        task.error_msg = "用户取消" if issued else "用户取消（任务已不在运行中）"
    await db.commit()
    await db.refresh(task)
    return CreateTaskResponse(id=task.id, status=task.status)


# ---------------------------------------------------------------------------
# Q&A on the contract
# ---------------------------------------------------------------------------


class AskRequest(BaseModel):
    question: str
    # When true, route the question through the configured reasoning model
    # (``DEEPSEEK_REASONER_MODEL``, default ``deepseek-reasoner``). The
    # streaming endpoint additionally surfaces the model's chain-of-thought
    # via ``reasoning_delta`` frames.
    reasoning: bool = False


class AskResponse(BaseModel):
    answer: str
    # Populated only on the non-streaming /ask endpoint when ``reasoning``
    # was requested AND the reasoner emitted a chain of thought. Always an
    # empty string for the regular ``deepseek-chat`` model.
    reasoning: str = ""
    model: str = ""


_ASK_SYSTEM = (
    "你是一位熟悉《民法典》及劳动 / 房屋租赁 / 借贷 / 服务 / 保密等常见合同类型的合同审查助手，"
    "正在为用户回答一个关于他们所上传合同的具体问题。"
    "请基于给定的合同原文用中文作答；要求："
    "1) 必须基于合同原文事实，不编造条款、不虚构金额；"
    "2) 引用条款、金额、期限时保留原文表述与编号；"
    "3) 若原文中没有相关约定，明确告知 '合同中未约定'，可补充一句依据《民法典》的默认规则作参考，但要标注 '（默认）'；"
    "4) 语气必须是 '风险提示 / 条款解读'，不得冒充律师出具法律意见，不得建议用户起诉 / 仲裁；"
    "5) 回答结构清晰，必要时用 1)/2)/3) 列点，不要超过 350 字。"
)


# Reasoning mode gets a prompt nudge that explicitly invites careful
# multi-step thinking. The reasoner model would do this anyway, but a
# clear instruction helps it stay focused on the paper's evidence rather
# than meandering into general reflection.
_ASK_SYSTEM_REASONING = (
    _ASK_SYSTEM
    + "\n\n额外说明：你处于「深度思考」模式。请先在内部仔细推理（例如逐条比对原文证据、检查推断链条、"
    "排除明显错误的解读），然后给出简洁、准确、可被原文支撑的最终答案。"
)


def _resolve_ask_model(reasoning: bool) -> tuple[str, str]:
    """Return (system_prompt, model_name) for the ask endpoints."""
    llm = get_llm()
    if reasoning:
        return _ASK_SYSTEM_REASONING, llm.reasoner_model
    return _ASK_SYSTEM, llm.default_model


@router.post(
    "/{task_id}/ask",
    response_model=AskResponse,
    dependencies=[Depends(enforce_ask_rate_limit)],
)
async def ask_about_task(
    task_id: str,
    payload: AskRequest,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
) -> AskResponse:
    """Answer an ad-hoc Chinese question about a previously-analysed contract.

    When ``payload.reasoning`` is true we route the question through the
    reasoning model. The non-streaming endpoint only returns the final
    answer in that case — to see the chain of thought, use
    ``/ask/stream`` instead.
    """
    user_msg = await _build_ask_context(task_id, payload, db, user)
    system_prompt, model = _resolve_ask_model(payload.reasoning)
    try:
        ans = await get_llm().chat(
            system_prompt, user_msg, temperature=0.3, model=model
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("ask failed")
        raise HTTPException(status_code=500, detail=f"DeepSeek 调用失败: {exc}") from exc

    return AskResponse(answer=(ans or "").strip(), model=model)


async def _build_ask_context(
    task_id: str,
    payload: AskRequest,
    db: AsyncSession,
    user: Optional[User] = None,
) -> str:
    """Shared input validation + scope-aware context slicing for the
    streaming and non-streaming ask endpoints. Returns the assembled user
    message, or raises HTTPException with a UI-friendly Chinese detail.

    Ownership check happens here so both /ask and /ask/stream stay
    behind the same gate — without it a user could /ask against
    another user's task by knowing the id.
    """
    q = (payload.question or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="问题不能为空")
    if len(q) > 800:
        raise HTTPException(status_code=400, detail="问题过长（≤ 800 字）")

    task = await db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _authorize_task(task, user)
    text = task.original_text or ""
    if not text.strip():
        raise HTTPException(status_code=400, detail="该任务没有原始文本可供问答")

    context = text
    if len(context) > 18000:
        # Contracts are usually short enough to fit, but a long master
        # services agreement plus appendices can blow past the model's
        # window — truncate from the tail so the parties / preamble are
        # always present in the prompt.
        context = context[:18000]

    return f"【问题】\n{q}\n\n【合同原文】\n{context}"


@router.post(
    "/{task_id}/ask/stream",
    dependencies=[Depends(enforce_ask_rate_limit)],
)
async def ask_about_task_stream(
    task_id: str,
    payload: AskRequest,
    db: AsyncSession = Depends(get_db),
    user: Optional[User] = Depends(current_user_or_legacy),
):
    """NDJSON streaming variant of /ask.

    Each newline-delimited frame is JSON-encoded:

    * ``{"start": {"model": "<name>", "reasoning": <bool>}}`` — opening
      frame so the UI knows which model is answering before the first
      token lands.
    * ``{"reasoning_delta": "<text>"}`` — chain-of-thought fragment
      (only emitted when the reasoner model is in use).
    * ``{"delta": "<text>"}`` — final-answer fragment.
    * ``{"done": true}``      — terminal frame, sent once the LLM stream ends.
    * ``{"error": "<msg>"}``  — terminal frame on failure.

    The non-stream /ask endpoint remains available for clients that don't
    care about progressive rendering.
    """
    user_msg = await _build_ask_context(task_id, payload, db, user)
    system_prompt, model = _resolve_ask_model(payload.reasoning)

    async def gen():
        # Emit a tiny opening frame so the UI can flip its label to
        # "deepseek-reasoner is thinking…" before any tokens arrive — for
        # the reasoner model the first reasoning chunk can take 5-10s.
        yield (
            json.dumps(
                {"start": {"model": model, "reasoning": payload.reasoning}},
                ensure_ascii=False,
            )
            + "\n"
        )
        try:
            async for kind, piece in get_llm().chat_stream_with_reasoning(
                system_prompt, user_msg, temperature=0.3, model=model
            ):
                if kind == "reasoning":
                    yield (
                        json.dumps(
                            {"reasoning_delta": piece}, ensure_ascii=False
                        )
                        + "\n"
                    )
                else:
                    yield (
                        json.dumps({"delta": piece}, ensure_ascii=False) + "\n"
                    )
            yield json.dumps({"done": True}, ensure_ascii=False) + "\n"
        except Exception as exc:  # noqa: BLE001
            logger.exception("ask stream failed")
            yield (
                json.dumps(
                    {"error": f"DeepSeek 调用失败: {exc}"}, ensure_ascii=False
                )
                + "\n"
            )

    return StreamingResponse(gen(), media_type="application/x-ndjson")
