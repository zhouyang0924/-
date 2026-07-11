"""Per-figure LLM analysis grounded in the document's main subject.

After ``extract_figures`` produces a list of figures (number + caption +
page) and ``contract_review`` produces an overview, this analyzer asks
the LLM to explain every figure in the context of that overview. The
result is stored inline on each figure dict as ``analysis = {what_shows,
relevance, key_insight, importance}``.

Inherited from the SCI-paper origin of this codebase — the prompt still
uses the variable names ``paper_overview`` / ``paper_abstract`` for
backward compatibility; the pipeline maps the contract overview onto
those slots so this module didn't need to fork.

A single batched LLM call covers all figures so we pay one round-trip
regardless of how many figures the PDF has.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from ..llm import get_llm, load_prompt

logger = logging.getLogger(__name__)


_PROMPT = load_prompt("contract/figures_analysis.txt")


# Caption gets truncated so a 30-figure paper with verbose captions can't
# blow past the model's context window in a single call.
_MAX_CAPTION_CHARS = 600
# Paper-context fields we feed in; trimmed to keep the user message lean
# (the prompt is already detailed).
_MAX_OVERVIEW_TLDR_CHARS = 400
_MAX_OVERVIEW_SUMMARY_CHARS = 1200


def _build_user_message(
    figures: List[Dict[str, Any]],
    paper_overview: Optional[Dict[str, Any]],
    paper_abstract: Optional[Dict[str, Any]],
) -> str:
    """Build the user message: paper context + figure inventory."""
    ov = paper_overview or {}
    ab = paper_abstract or {}

    lines: List[str] = ["=== 论文背景 ==="]
    title_en = (ov.get("title_guess") or "").strip()
    title_zh = (ov.get("title_zh") or "").strip()
    if title_en:
        lines.append(f"英文标题: {title_en}")
    if title_zh:
        lines.append(f"中文标题: {title_zh}")

    discipline = (ov.get("discipline") or "").strip()
    if discipline:
        lines.append(f"学科领域: {discipline}")

    tldr = (ov.get("tldr_one_sentence") or "").strip()
    if tldr:
        lines.append(f"一句话核心: {tldr[:_MAX_OVERVIEW_TLDR_CHARS]}")

    summary = (ov.get("one_paragraph_summary") or "").strip()
    if summary:
        lines.append(f"全文要点: {summary[:_MAX_OVERVIEW_SUMMARY_CHARS]}")

    abs_one = (ab.get("one_liner") or "").strip()
    if abs_one and abs_one != tldr:
        lines.append(f"摘要要点: {abs_one[:_MAX_OVERVIEW_TLDR_CHARS]}")

    abs_finding = (ab.get("core_finding") or "").strip()
    if abs_finding:
        lines.append(f"核心发现: {abs_finding[:_MAX_OVERVIEW_TLDR_CHARS]}")

    lines.append("")
    lines.append("=== 图片清单 ===")
    for f in figures:
        num = f.get("number")
        cap = (f.get("caption") or "").strip().replace("\n", " ")
        if len(cap) > _MAX_CAPTION_CHARS:
            cap = cap[:_MAX_CAPTION_CHARS] + "…"
        page = f.get("page", 0)
        if not cap:
            lines.append(f"Figure {num} (第 {int(page) + 1} 页): [无 caption]")
        else:
            lines.append(f"Figure {num} (第 {int(page) + 1} 页): {cap}")
    lines.append("")
    lines.append("请为每一张 figure 输出对应的中文导读。")

    return "\n".join(lines)


def _validate_analysis(item: Any, expected_num: int) -> Optional[Dict[str, str]]:
    """Coerce one LLM analysis item into our canonical shape.

    Returns ``None`` when the item is so malformed that there's no useful
    content to surface — the caller can then fall back to a caption-only
    display.
    """
    if not isinstance(item, dict):
        return None
    what = str(item.get("what_shows") or "").strip()
    rel = str(item.get("relevance") or "").strip()
    insight = str(item.get("key_insight") or "").strip()
    importance = str(item.get("importance") or "").strip()
    # Normalise importance to one of three canonical buckets.
    if importance not in ("核心", "重要", "辅助"):
        importance = "辅助"
    if not (what or rel or insight):
        return None
    return {
        "what_shows": what,
        "relevance": rel,
        "key_insight": insight,
        "importance": importance,
    }


async def analyze_figures(
    figures: List[Dict[str, Any]],
    *,
    paper_overview: Optional[Dict[str, Any]] = None,
    paper_abstract: Optional[Dict[str, Any]] = None,
) -> Dict[int, Dict[str, str]]:
    """Return a ``{figure_number: analysis_dict}`` mapping.

    Empty / missing analyses are omitted from the output. The caller is
    responsible for merging the returned analyses onto each figure dict.

    Never raises on LLM failure — returns an empty dict instead so the
    pipeline can continue without the analysis layer.
    """
    if not figures:
        return {}

    user_msg = _build_user_message(figures, paper_overview, paper_abstract)

    try:
        data = await get_llm().chat_json(_PROMPT, user_msg, temperature=0.3)
    except Exception:  # noqa: BLE001
        logger.exception("figures_analysis LLM call failed")
        return {}

    if not isinstance(data, dict):
        logger.warning("figures_analysis: top-level response is not an object")
        return {}

    items = data.get("figures")
    if not isinstance(items, list):
        logger.warning("figures_analysis: missing or non-list 'figures' field")
        return {}

    out: Dict[int, Dict[str, str]] = {}
    available_nums = {int(f["number"]) for f in figures if "number" in f}
    for raw in items:
        if not isinstance(raw, dict):
            continue
        try:
            num = int(raw.get("number"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if num not in available_nums:
            # LLM hallucinated a figure number we don't actually have —
            # silently drop it rather than attach to a wrong figure.
            continue
        normalised = _validate_analysis(raw, num)
        if normalised is not None:
            out[num] = normalised

    logger.info(
        "figures_analysis: returned %d/%d analyses", len(out), len(figures)
    )
    return out
