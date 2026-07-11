"""Contract review analyzer.

Multi-stage pipeline that turns raw contract text into a structured
:class:`~app.schemas.ContractAnalysisResult` payload:

1. ``overview``        — single LLM call detects contract type, parties,
                         period, value, jurisdiction and gives the user
                         a one-sentence verdict.
2. ``clauses`` ‖ ``missing`` — run in parallel after the overview lands.
   Both are seeded with the overview header so the LLM knows which
   contract type's checklist to apply.
3. ``summary``         — final 500-800 字 advisory letter, fed the
                         structured findings (not the full text again)
                         to keep the user message lean.

Per-stage failures degrade gracefully: a failed clauses call still lets
the user see the overview + summary; a failed summary still lets them
see the structured findings. We only return a hard error if even the
overview stage fails, since downstream stages depend on knowing the
contract type.

The result is always validated through ``ContractAnalysisResult`` before
being returned, so the frontend can rely on every field being present
even when the LLM omits or mistypes something.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from typing import Any, Awaitable, Callable, Dict, List, Optional

from pydantic import ValidationError

from ..knowledge.kg_index import match_kg_for_clauses
from ..knowledge.regulation_index import ground_clause_citations
from ..llm import get_llm, load_prompt
from ..schemas import ContractAnalysisResult

logger = logging.getLogger(__name__)


def _normalize_label(s: str | None) -> str:
    """NFKC-normalize and strip a role / name label for fuzzy matching.

    Handles full-/half-width punctuation drift (e.g. "甲方 " vs "甲方"),
    plus other Unicode compatibility differences the LLM occasionally
    emits between regenerations.
    """
    if not s:
        return ""
    return unicodedata.normalize("NFKC", s).strip()


# ---------------------------------------------------------------------------
# Prompt cache
# ---------------------------------------------------------------------------

_PROMPTS: Dict[str, str] = {
    "overview":        load_prompt("contract/overview.txt"),
    "clauses":         load_prompt("contract/clauses.txt"),
    "missing_clauses": load_prompt("contract/missing_clauses.txt"),
    "summary":         load_prompt("contract/summary.txt"),
}


# Per-call input length cap. DeepSeek V3 advertises a 128K context, but
# real contracts almost never exceed 30K Chinese characters; capping at
# 60K keeps token cost bounded while leaving headroom for unusually long
# master service agreements. Truncated tasks surface ``_meta.truncated``
# so the frontend can show a banner.
INPUT_CAP_CHARS = 60_000

# Severity buckets the prompt is allowed to emit. Anything else is
# coerced to "无" (no issue) so downstream code can treat severity as a
# closed enum.
_SEVERITY_VALUES = ("高", "中", "低", "无")


# ---------------------------------------------------------------------------
# Callback type — used by the pipeline to publish SSE events as each
# stage finishes. ``kind`` is a short tag ("overview" / "clauses" /
# "summary") and ``data`` is whatever the stage produced.
# ---------------------------------------------------------------------------

ProgressCallback = Callable[[str, Dict[str, Any]], Awaitable[None]]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _truncate(text: str, cap: int = INPUT_CAP_CHARS) -> str:
    """Cap text to ``cap`` chars from the head; contracts put the
    operative clauses up front, so head-truncation loses the least."""
    if not text:
        return ""
    if len(text) <= cap:
        return text
    return text[:cap]


def _normalise_severity(value: Any) -> str:
    """Coerce an LLM-emitted severity value to one of ``高 / 中 / 低 / 无``."""
    if not isinstance(value, str):
        return "无"
    s = value.strip()
    return s if s in _SEVERITY_VALUES else "无"


def _overview_header(overview: Dict[str, Any]) -> str:
    """Build the short "合同基本信息" preamble fed into the clauses /
    missing prompts so the LLM picks the right contract-type checklist."""
    lines: List[str] = ["=== 合同基本信息 ==="]
    ct = (overview.get("contract_type") or "").strip()
    if ct:
        lines.append(f"合同类型: {ct}")

    parties = overview.get("parties") or []
    if isinstance(parties, list) and parties:
        party_lines: List[str] = []
        for p in parties:
            if not isinstance(p, dict):
                continue
            name = (p.get("name") or "").strip() or "（未填写）"
            role = (p.get("role") or "").strip() or "（未填写）"
            party_lines.append(f"  - {role}: {name}")
        if party_lines:
            lines.append("当事人:")
            lines.extend(party_lines)

    for key, label in (
        ("contract_value",  "金额"),
        ("contract_period", "期限"),
        ("governing_law",   "适用法律"),
        ("jurisdiction",    "管辖"),
    ):
        v = overview.get(key)
        if isinstance(v, str) and v.strip():
            lines.append(f"{label}: {v.strip()}")

    fairness = (overview.get("overall_fairness") or "").strip()
    if fairness:
        lines.append(f"整体公平性初判: {fairness}")

    tldr = (overview.get("tldr") or "").strip()
    if tldr:
        lines.append(f"一句话总评: {tldr}")

    # If the user has identified themself as one of the parties, surface
    # it loudly so the downstream prompts know whose side to argue from.
    # Without this line, the analyzer stays neutral.
    user_party = next(
        (
            p
            for p in (overview.get("parties") or [])
            if isinstance(p, dict) and p.get("is_user")
        ),
        None,
    )
    if user_party:
        role = (user_party.get("role") or "").strip()
        name = (user_party.get("name") or "").strip()
        if role and name:
            label = f"{role}（{name}）"
        else:
            label = role or name
        if label:
            lines.append("")
            lines.append("=== 用户身份 ===")
            lines.append(
                f"你（用户）在本合同中的身份是 **{label}**。所有风险判断、"
                f"严重度评级、改写建议、最终建议信都必须从你这一方的利益视角出发，"
                f"对你不利的条款要重点指出，对方义务过轻或权利过强的地方要标注为风险。"
            )

    return "\n".join(lines)


def _validate_overview(raw: Any) -> Dict[str, Any]:
    """Coerce the LLM overview response into a valid ``ContractOverview``
    dict. Falls back to defaults for any field the LLM omitted or
    mistyped, so the rest of the pipeline can rely on the shape."""
    from ..schemas import ContractOverview

    if not isinstance(raw, dict):
        logger.warning("overview: top-level response is not an object")
        return ContractOverview().model_dump()
    try:
        return ContractOverview.model_validate(raw).model_dump()
    except ValidationError as exc:
        logger.warning("overview: validation failed (%s); falling back to defaults", exc)
        # Best-effort field-by-field salvage so we don't lose everything
        # because of one bad sub-field.
        salvaged = ContractOverview()
        for field in salvaged.model_fields:
            if field in raw:
                try:
                    setattr(salvaged, field, raw[field])
                except Exception:  # noqa: BLE001
                    pass
        return salvaged.model_dump()


def _validate_clauses(raw: Any) -> List[Dict[str, Any]]:
    """Coerce the LLM clauses response into a clean list of
    ``ClauseAnalysis`` dicts. Drops malformed entries silently."""
    from ..schemas import ClauseAnalysis

    if not isinstance(raw, dict):
        return []
    items = raw.get("clauses")
    if not isinstance(items, list):
        return []

    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # Coerce severity before validation so the Literal accepts it.
        item["severity"] = _normalise_severity(item.get("severity"))
        try:
            out.append(ClauseAnalysis.model_validate(item).model_dump())
        except ValidationError as exc:
            logger.debug("clause dropped (%s): %s", exc, item)

    # Sort by severity (high → no), preserving original order within a bucket.
    severity_rank = {"高": 0, "中": 1, "低": 2, "无": 3}
    out.sort(key=lambda c: severity_rank.get(c.get("severity", "无"), 3))
    return out


def _validate_missing(raw: Any) -> List[Dict[str, Any]]:
    """Coerce the LLM missing-clauses response into clean
    ``MissingClause`` dicts."""
    from ..schemas import MissingClause

    if not isinstance(raw, dict):
        return []
    items = raw.get("missing_clauses")
    if not isinstance(items, list):
        return []

    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item["severity"] = _normalise_severity(item.get("severity"))
        try:
            out.append(MissingClause.model_validate(item).model_dump())
        except ValidationError as exc:
            logger.debug("missing_clause dropped (%s): %s", exc, item)

    severity_rank = {"高": 0, "中": 1, "低": 2, "无": 3}
    out.sort(key=lambda c: severity_rank.get(c.get("severity", "无"), 3))
    return out


def _recompute_counts(
    overview: Dict[str, Any],
    clauses: List[Dict[str, Any]],
    missing: List[Dict[str, Any]],
) -> None:
    """Overwrite ``overview`` risk counts with the authoritative numbers
    derived from the actual clauses / missing analyses. Mutates in place."""
    overview["risk_count_high"] = sum(1 for c in clauses if c.get("severity") == "高")
    overview["risk_count_medium"] = sum(1 for c in clauses if c.get("severity") == "中")
    overview["missing_count"] = len(missing)


def _summarise_clauses_for_summary(clauses: List[Dict[str, Any]]) -> str:
    """Render the clauses array as a compact bullet list to feed into the
    summary prompt — saves tokens vs. shipping the contract text again."""
    if not clauses:
        return "（无明显风险条款）"
    lines: List[str] = []
    for c in clauses:
        num = (c.get("clause_number") or "?").strip()
        sev = c.get("severity", "无")
        issue = (c.get("issue_type") or "").strip()
        title = (c.get("clause_title") or "").strip()
        explanation = (c.get("explanation") or "").strip()
        head = f"- [{sev}] {num}"
        if title:
            head += f"（{title}）"
        if issue:
            head += f" — {issue}"
        lines.append(head)
        if explanation:
            # Indent the explanation so the bullet structure stays tidy.
            lines.append(f"  说明：{explanation}")
        revision = (c.get("suggested_revision") or "").strip()
        if revision:
            lines.append(f"  建议改写：{revision[:200]}")
    return "\n".join(lines)


def _summarise_missing_for_summary(missing: List[Dict[str, Any]]) -> str:
    if not missing:
        return "（无明显缺失条款）"
    lines: List[str] = []
    for m in missing:
        sev = m.get("severity", "无")
        name = (m.get("clause_name") or "").strip() or "（未命名条款）"
        why = (m.get("why_needed") or "").strip()
        head = f"- [{sev}] {name}"
        lines.append(head)
        if why:
            lines.append(f"  原因：{why}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Per-stage LLM calls
# ---------------------------------------------------------------------------


async def _run_overview(text: str) -> Dict[str, Any]:
    """Stage 1 — call the overview prompt; returns the validated overview
    dict (defaults filled in if the LLM omitted fields). Re-raises on
    network / API errors so the caller can mark the whole analysis as
    failed."""
    raw = await get_llm().chat_json(
        _PROMPTS["overview"], _truncate(text), temperature=0.3
    )
    return _validate_overview(raw)


async def _run_clauses(text: str, overview: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Stage 2a — per-clause risk analysis. Best-effort: returns ``[]`` on
    failure so the rest of the pipeline keeps going."""
    user_msg = f"{_overview_header(overview)}\n\n=== 合同正文 ===\n{_truncate(text)}"
    try:
        raw = await get_llm().chat_json(_PROMPTS["clauses"], user_msg, temperature=0.3)
    except Exception:  # noqa: BLE001
        logger.exception("clauses stage failed")
        return []
    return _validate_clauses(raw)


async def _run_missing(text: str, overview: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Stage 2b — missing-clauses checklist. Best-effort: returns ``[]``
    on failure."""
    user_msg = f"{_overview_header(overview)}\n\n=== 合同正文 ===\n{_truncate(text)}"
    try:
        raw = await get_llm().chat_json(
            _PROMPTS["missing_clauses"], user_msg, temperature=0.3
        )
    except Exception:  # noqa: BLE001
        logger.exception("missing_clauses stage failed")
        return []
    return _validate_missing(raw)


async def _run_summary(
    overview: Dict[str, Any],
    clauses: List[Dict[str, Any]],
    missing: List[Dict[str, Any]],
) -> str:
    """Stage 3 — final advisory letter. Best-effort: returns ``""`` on
    failure so the rest of the result is still surfaced."""
    sections: List[str] = ["=== 合同基本信息 ===", _overview_header(overview)]
    sections.append("\n=== 风险条款明细 ===")
    sections.append(_summarise_clauses_for_summary(clauses))
    sections.append("\n=== 缺失条款明细 ===")
    sections.append(_summarise_missing_for_summary(missing))
    user_msg = "\n".join(sections)
    try:
        raw = await get_llm().chat_json(_PROMPTS["summary"], user_msg, temperature=0.4)
    except Exception:  # noqa: BLE001
        logger.exception("summary stage failed")
        return ""
    if not isinstance(raw, dict):
        return ""
    summary = raw.get("summary")
    return summary.strip() if isinstance(summary, str) else ""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def analyze_contract(
    text: str,
    *,
    user_party_role: Optional[str] = None,
    user_party_name: Optional[str] = None,
    on_overview_done: Optional[ProgressCallback] = None,
    on_clause_done: Optional[ProgressCallback] = None,
    on_summary_done: Optional[ProgressCallback] = None,
) -> Dict[str, Any]:
    """Run the contract review pipeline and return a validated
    :class:`ContractAnalysisResult` payload as a dict.

    Stages are sequenced so that the **fast** overview lands first
    (frontend renders the type/parties card immediately), then clauses
    and missing-clauses run in parallel, and finally the summary is
    composed from the structured findings.

    Parameters
    ----------
    user_party_role:
        Optional role label (e.g. ``"承租人"`` / ``"乙方"``) identifying
        which party in the contract is the user. When set, the
        clauses / missing / summary stages are instructed to write from
        that party's perspective, and the matching party in the
        regenerated ``overview.parties`` is marked with ``is_user=True``
        so the perspective survives across reruns. Pass ``None`` for
        the first run (perspective is set later by the user via
        ``PATCH /tasks/{id}/perspective``).
    user_party_name:
        Optional fallback identifier — the party's *name* (e.g. company
        name or individual). Used when role matching fails because the
        LLM relabelled the same party across regenerations (e.g.
        "甲方" → "出租方"). Names are compared with the same NFKC
        normalization as roles.

    Network / API errors in the **overview** stage propagate so the
    pipeline marks the task as failed. Failures in clauses / missing /
    summary degrade gracefully — the user still gets whatever did succeed.
    """
    raw_chars = len(text or "")
    truncated_text = _truncate(text or "")
    truncated = raw_chars > len(truncated_text)
    logger.info(
        "contract_review: start chars=%d (truncated=%s) user_role=%r user_name=%r",
        raw_chars, truncated, user_party_role, user_party_name,
    )

    # Stage 1 — overview. This one is allowed to raise: without a
    # contract type we can't run the type-specific checklists.
    overview = await _run_overview(truncated_text)

    # Mirror the user's chosen perspective onto the freshly-generated
    # parties array. The overview LLM call doesn't know about it, so we
    # patch it here. Match strategy (after NFKC normalization, in order):
    #   1. role exact match — the common case across reruns
    #   2. name exact match — survives LLM role relabelling
    # If neither hits, perspective is dropped (logged) — better than
    # silently flipping the user to the wrong party.
    if user_party_role or user_party_name:
        target_role = _normalize_label(user_party_role)
        target_name = _normalize_label(user_party_name)
        matched = False
        if target_role:
            for p in overview.get("parties") or []:
                if not isinstance(p, dict):
                    continue
                if _normalize_label(p.get("role")) == target_role:
                    p["is_user"] = True
                    matched = True
                    break
        if not matched and target_name:
            for p in overview.get("parties") or []:
                if not isinstance(p, dict):
                    continue
                if _normalize_label(p.get("name")) == target_name:
                    p["is_user"] = True
                    matched = True
                    logger.info(
                        "contract_review: matched user party by name=%r "
                        "(role drift: stashed=%r, new=%r)",
                        target_name, target_role, p.get("role"),
                    )
                    break
        if not matched:
            logger.info(
                "contract_review: user_party_role=%r name=%r did not match "
                "any regenerated party; perspective dropped",
                target_role, target_name,
            )

    if on_overview_done is not None:
        try:
            await on_overview_done("overview", overview)
        except Exception:  # noqa: BLE001
            logger.exception("on_overview_done callback failed")

    # Stage 2 — clauses + missing in parallel.
    clauses, missing = await asyncio.gather(
        _run_clauses(truncated_text, overview),
        _run_missing(truncated_text, overview),
    )

    # Authoritative counts derived from the actual analyses.
    _recompute_counts(overview, clauses, missing)

    # Ground each finding's legal_basis against the local 法律条文要点库 so
    # the cited statute article is verifiable instead of a free-text citation
    # the LLM may have hallucinated. Deterministic; mutates ``clauses`` in
    # place and degrades gracefully on any failure.
    try:
        ground_clause_citations(clauses)
    except Exception:  # noqa: BLE001
        logger.exception("law grounding failed; keeping raw legal_basis")

    # Map findings onto the knowledge graph and traverse the curated relations
    # into a hit subgraph (风险→后果/措施). Deterministic; attaches ``kg_path``
    # to each clause in place and returns the task-level 命中 N/56 summary so
    # the graph genuinely participates in the analysis, not just decoration.
    kg_match: Dict[str, Any] = {}
    try:
        kg_match = match_kg_for_clauses(
            clauses, overall_fairness=overview.get("overall_fairness")
        )
    except Exception:  # noqa: BLE001
        logger.exception("kg matching failed; continuing without kg_match")

    # Surface the per-clause results to the SSE stream (lets the
    # frontend render the risk list before the summary lands).
    if on_clause_done is not None:
        for c in clauses:
            try:
                await on_clause_done("clause", c)
            except Exception:  # noqa: BLE001
                logger.exception("on_clause_done callback failed")

    # Stage 3 — final advisory summary.
    summary_text = await _run_summary(overview, clauses, missing)
    if on_summary_done is not None:
        try:
            await on_summary_done("summary", {"summary": summary_text})
        except Exception:  # noqa: BLE001
            logger.exception("on_summary_done callback failed")

    # Final shape — let Pydantic guarantee every field is present /
    # well-typed before we hand the dict off to the persistence layer.
    out = {
        "overview": overview,
        "clauses": clauses,
        "missing_clauses": missing,
        "summary": summary_text,
        "kg_match": kg_match,
    }
    try:
        validated = ContractAnalysisResult.model_validate(out).model_dump()
    except ValidationError:
        # Should never happen given per-field coercion above, but guard
        # against a future schema tightening.
        logger.exception("contract_review: final validation failed; returning raw dict")
        validated = out

    logger.info(
        "contract_review: done clauses=%d missing=%d summary_chars=%d",
        len(clauses), len(missing), len(summary_text),
    )
    return validated


__all__ = ["analyze_contract"]
