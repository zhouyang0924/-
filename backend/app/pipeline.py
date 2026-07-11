"""Task orchestration: runs the contract-review analyzers and broadcasts
SSE events.

Stages
------
1. ``figures``           — extract embedded images / scans from the PDF
2. ``contract_review``   — LLM-driven contract risk analysis
3. ``figures_analysis``  — (post-processing) LLM caption for each figure

Each stage emits ``stage_start`` and ``stage_done`` (or ``stage_error``).
``contract_review`` additionally emits fine-grained events
(``contract_overview_done``, ``contract_clause_done``, ``contract_summary_done``)
so the frontend can stream-render as the analyzer walks through the
contract.

The pub/sub layer is in-memory and per-task; for multi-replica deploys
swap ``_subscribers`` for Redis Pub/Sub or similar.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from .analyzers import analyze_contract, analyze_figures
from .config import get_settings
from .db import SessionLocal
from .extract_figures import extract_figures_from_pdf
from .llm import record_usage, usage_stage
from .models import Task

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# In-memory pub/sub
# ---------------------------------------------------------------------------

_subscribers: Dict[str, List[asyncio.Queue]] = defaultdict(list)

# task_id -> the asyncio.Task currently running its pipeline. Used by the
# /cancel endpoint to call .cancel() on the right Task object.
_running_tasks: Dict[str, asyncio.Task] = {}


def register_running(task_id: str, task: asyncio.Task) -> None:
    """Record a freshly started pipeline Task so it can be cancelled later."""
    _running_tasks[task_id] = task
    task.add_done_callback(lambda _t: _running_tasks.pop(task_id, None))


def cancel_task(task_id: str) -> bool:
    """Request cancellation of a running pipeline. Returns True if a Task
    was found and ``.cancel()`` was issued; False if no live task exists."""
    t = _running_tasks.get(task_id)
    if t is None or t.done():
        return False
    t.cancel()
    return True


def subscribe(task_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=200)
    _subscribers[task_id].append(q)
    return q


def unsubscribe(task_id: str, queue: asyncio.Queue) -> None:
    if task_id in _subscribers:
        try:
            _subscribers[task_id].remove(queue)
        except ValueError:
            pass
        if not _subscribers[task_id]:
            _subscribers.pop(task_id, None)


def _publish(task_id: str, message: dict) -> None:
    """Non-blocking fan-out to all subscribers."""
    for q in list(_subscribers.get(task_id, [])):
        try:
            q.put_nowait(message)
        except asyncio.QueueFull:
            logger.warning("subscriber queue full for task %s, dropping event", task_id)


# ---------------------------------------------------------------------------
# Task persistence helpers
# ---------------------------------------------------------------------------


async def _update_task(session: AsyncSession, task_id: str, **fields: Any) -> Task | None:
    task = await session.get(Task, task_id)
    if not task:
        return None
    for k, v in fields.items():
        setattr(task, k, v)
    await session.commit()
    await session.refresh(task)
    return task


# ---------------------------------------------------------------------------
# Stage registry — used by ``run_pipeline``'s ``stages=`` filter so the
# rerun endpoint can refresh just one stage.
# ---------------------------------------------------------------------------


StageRunner = Callable[[str, str], Awaitable[None]]


def _all_stages() -> Dict[str, StageRunner]:
    return {
        "figures": _run_figures,
        "contract_review": _run_contract_review,
    }


# Post-processing stages run sequentially after the main parallel stages.
# Listed separately because they depend on the output of the parallel
# stages and must therefore run *after* them.
_POST_STAGES = ("figures_analysis",)


# ---------------------------------------------------------------------------
# Main entry
# ---------------------------------------------------------------------------


async def run_pipeline(
    task_id: str,
    *,
    stages: Tuple[str, ...] | None = None,
) -> None:
    """Run analyzer stages for a task and broadcast progress.

    Parameters
    ----------
    task_id:
        UUID of the task to analyse.
    stages:
        Optional whitelist of stage names to run. ``None`` runs the full
        pipeline (figures + contract_review + figures_analysis). Pass e.g.
        ``("contract_review",)`` from the rerun endpoint to refresh just
        the analysis without re-extracting figures.
    """
    logger.info("pipeline: start task=%s stages=%s", task_id, stages or "ALL")
    t0 = time.monotonic()
    started_iso = datetime.now(timezone.utc).isoformat()
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if not task:
            logger.error("pipeline: task %s missing", task_id)
            return
        text = task.original_text
        await _update_task(session, task_id, status="processing")

    available = _all_stages()
    selected: List[StageRunner]
    run_post: List[str]
    if stages is None:
        selected = list(available.values())
        run_post = list(_POST_STAGES)
    else:
        selected = [available[s] for s in stages if s in available]
        run_post = [s for s in stages if s in _POST_STAGES]
    if not selected and not run_post:
        logger.error("pipeline: no valid stages in %s", stages)
        async with SessionLocal() as session:
            await _update_task(
                session,
                task_id,
                status="failed",
                error_msg=f"无效的 stage: {stages}",
            )
        return

    _publish(task_id, {"event": "stage_start", "stage": "pipeline", "label": "开始分析"})

    # Bind one usage accumulator for the whole pipeline run. ``LLM.chat``
    # calls inherit the contextvar through asyncio.gather, so every stage
    # — including parallel ones — feeds into the same totals. Per-stage
    # breakdown comes from the ``usage_stage`` tags set in each runner.
    with record_usage() as usage:

        def _progress_payload(extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            payload: Dict[str, Any] = {
                "started_at": started_iso,
                "completed_at": datetime.now(timezone.utc).isoformat(),
                "duration_ms": elapsed_ms,
                "usage": usage.to_dict(),
            }
            if extra:
                payload.update(extra)
            return payload

        try:
            if selected:
                await asyncio.gather(*[runner(task_id, text) for runner in selected])
            # Post-processing: LLM-caption every extracted figure now that we
            # have both ``result_figures`` and ``result_contract`` available.
            # Best-effort: failures here don't fail the whole pipeline since
            # we still have the extracted figures + captions to show.
            if "figures_analysis" in run_post:
                try:
                    await _run_figures_analysis(task_id)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "figures_analysis failed for task %s", task_id, exc_info=True
                    )
            async with SessionLocal() as session:
                await _update_task(
                    session,
                    task_id,
                    status="done",
                    progress=_progress_payload({"outcome": "done"}),
                )
            logger.info(
                "pipeline: done task=%s elapsed_ms=%d tokens=%d calls=%d",
                task_id,
                int((time.monotonic() - t0) * 1000),
                usage.total_tokens,
                usage.calls,
            )
            _publish(task_id, {"event": "done"})
        except asyncio.CancelledError:
            logger.info("pipeline cancelled for task %s", task_id)
            try:
                async with SessionLocal() as session:
                    await _update_task(
                        session,
                        task_id,
                        status="cancelled",
                        error_msg="用户取消",
                        progress=_progress_payload({"outcome": "cancelled"}),
                    )
            except Exception:  # noqa: BLE001
                logger.exception("failed to mark task %s as cancelled", task_id)
            _publish(task_id, {"event": "cancelled"})
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("pipeline failed for task %s", task_id)
            msg = str(exc)
            async with SessionLocal() as session:
                await _update_task(
                    session,
                    task_id,
                    status="failed",
                    error_msg=msg,
                    progress=_progress_payload({"outcome": "failed", "error": msg[:500]}),
                )
            _publish(task_id, {"event": "failed", "message": msg})
        finally:
            _publish(task_id, {"event": "end"})


# ---------------------------------------------------------------------------
# Stage runners
# ---------------------------------------------------------------------------


async def _run_figures(task_id: str, text: str) -> None:
    """Extract figures from the uploaded PDF. No-op for non-PDF tasks.

    Contracts rarely have embedded figures, but floor plans, equipment
    photos, and stamped/signature pages are common attachments — keep
    the extraction stage so they show up alongside the textual review.
    """
    _publish(task_id, {"event": "stage_start", "stage": "figures", "label": "提取附件图片"})

    settings = get_settings()
    upload_dir = Path(settings.upload_dir)
    figures_dir = Path(settings.figures_dir) / task_id

    pdf_paths = sorted(upload_dir.glob(f"{task_id}.pdf"))
    if not pdf_paths:
        # Not a PDF task — emit an empty stage_done so the frontend stops
        # spinning on this stage.
        _publish(task_id, {"event": "stage_done", "stage": "figures", "data": []})
        return

    try:
        pdf_bytes = await asyncio.to_thread(pdf_paths[0].read_bytes)
        figures = await asyncio.to_thread(extract_figures_from_pdf, pdf_bytes, figures_dir)
    except Exception as exc:  # noqa: BLE001
        logger.exception("figure extraction failed")
        _publish(
            task_id,
            {"event": "stage_error", "stage": "figures", "message": str(exc)},
        )
        return

    async with SessionLocal() as session:
        await _update_task(session, task_id, result_figures=figures)

    _publish(task_id, {
        "event": "stage_done",
        "stage": "figures",
        "data": figures,
    })
    logger.info("figures: task=%s extracted %d figures", task_id, len(figures))


async def _run_figures_analysis(task_id: str) -> None:
    """Post-processing: LLM-caption every extracted figure in the context
    of the contract's main subject.

    Depends on:
        - ``result_figures`` populated by ``_run_figures``
        - ``result_contract`` populated by ``_run_contract_review``
          (we read the overview to ground the caption)

    No-ops gracefully when either is missing.
    """
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if not task or not task.result_figures:
            return
        figures = list(task.result_figures)
        contract = dict(task.result_contract or {})

    if not figures:
        return

    _publish(task_id, {
        "event": "stage_start",
        "stage": "figures_analysis",
        "label": "图片解读",
    })

    overview = contract.get("overview") if isinstance(contract.get("overview"), dict) else None
    # The figures analyzer was originally designed for SCI papers and
    # reads ``paper_overview`` / ``paper_abstract`` keys. Map our contract
    # overview onto those slots so we don't have to fork the analyzer.
    paper_overview = overview
    paper_abstract = (
        {"summary": contract.get("summary", "")} if contract.get("summary") else None
    )

    try:
        with usage_stage("figures_analysis"):
            analyses = await analyze_figures(
                figures,
                paper_overview=paper_overview,
                paper_abstract=paper_abstract,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("figures_analysis failed")
        _publish(task_id, {
            "event": "stage_error",
            "stage": "figures_analysis",
            "message": str(exc),
        })
        return

    if not analyses:
        _publish(task_id, {
            "event": "stage_done",
            "stage": "figures_analysis",
            "data": figures,
        })
        return

    enriched: List[Dict[str, Any]] = []
    for f in figures:
        out = dict(f)
        a = analyses.get(int(f.get("number", -1)))
        if a:
            out["analysis"] = a
        enriched.append(out)

    async with SessionLocal() as session:
        await _update_task(session, task_id, result_figures=enriched)

    _publish(task_id, {
        "event": "stage_done",
        "stage": "figures_analysis",
        "data": enriched,
    })
    logger.info(
        "figures_analysis: task=%s analysed %d/%d figures",
        task_id, len(analyses), len(figures),
    )


async def _run_contract_review(task_id: str, text: str) -> None:
    """Run the contract-review analyzer and persist its output.

    Currently a thin wrapper around the (stub) analyzer — the real
    multi-stage prompts will plug in here without changing the SSE
    event names.
    """
    _publish(
        task_id,
        {"event": "stage_start", "stage": "contract_review", "label": "合同审查"},
    )

    async def on_overview_done(_kind: str, data: Dict[str, Any]) -> None:
        _publish(task_id, {"event": "contract_overview_done", "data": data})

    async def on_clause_done(_kind: str, data: Dict[str, Any]) -> None:
        _publish(task_id, {"event": "contract_clause_done", "data": data})

    async def on_summary_done(_kind: str, data: Dict[str, Any]) -> None:
        _publish(task_id, {"event": "contract_summary_done", "data": data})

    # Carry the user-chosen perspective across reruns. Two sources, in
    # priority order:
    #   1. ``_pending_user_role`` sentinel stashed by the rerun handler
    #      *before* it wipes ``result_contract``. This is the only signal
    #      that survives a contract_review rerun. Modern shape is a dict
    #      ``{"role": ..., "name": ...}``; legacy was a plain string.
    #   2. ``is_user=true`` on the persisted overview parties — used on
    #      the very first run (no rerun in flight) when PATCH /perspective
    #      flipped the flag and the user hit "rerun" without us having
    #      stashed a sentinel.
    user_party_role: str | None = None
    user_party_name: str | None = None
    async with SessionLocal() as session:
        existing = await session.get(Task, task_id)
        if existing and existing.result_contract:
            rc = existing.result_contract or {}
            sentinel = rc.get("_pending_user_role")
            if isinstance(sentinel, dict):
                user_party_role = (sentinel.get("role") or "").strip() or None
                user_party_name = (sentinel.get("name") or "").strip() or None
            elif isinstance(sentinel, str) and sentinel.strip():
                user_party_role = sentinel.strip()
            else:
                ov = rc.get("overview") or {}
                for p in (ov.get("parties") or []):
                    if isinstance(p, dict) and p.get("is_user"):
                        role = (p.get("role") or "").strip()
                        name = (p.get("name") or "").strip()
                        if role:
                            user_party_role = role
                        if name:
                            user_party_name = name
                        break

    try:
        # Tag every LLM call inside the analyzer so its tokens land in the
        # ``contract_review`` bucket of the pipeline's usage accumulator.
        with usage_stage("contract_review"):
            result = await analyze_contract(
                text,
                user_party_role=user_party_role,
                user_party_name=user_party_name,
                on_overview_done=on_overview_done,
                on_clause_done=on_clause_done,
                on_summary_done=on_summary_done,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("contract_review failed")
        _publish(
            task_id,
            {"event": "stage_error", "stage": "contract_review", "message": str(exc)},
        )
        return

    # Mirror the detected contract type onto the top-level column so the
    # history list can filter on it without parsing the JSON blob.
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    contract_type = (overview.get("contract_type") or "").strip() or None

    async with SessionLocal() as session:
        await _update_task(
            session,
            task_id,
            result_contract=result,
            contract_type=contract_type,
        )
    _publish(
        task_id,
        {"event": "stage_done", "stage": "contract_review", "data": result},
    )
