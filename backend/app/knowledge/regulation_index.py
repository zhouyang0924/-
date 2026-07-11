"""Lightweight, dependency-free law-clause retriever + citation grounding.

The LLM is good at *describing* a contract risk but unreliable at citing the
exact statute article. This module grounds each finding against a curated
法律条文要点库 (``regulations.json``):

- ``search``  — score articles by issue-tag match + keyword overlap (no
  vectors, fully deterministic, runs offline → reproducible in the eval).
- ``ground_clause_citations`` — attach verifiable ``citations`` to each clause
  and rewrite ``legal_basis`` to a real "依据：《法律名》第 N 条——要点" string
  while preserving any "推理链：…" the LLM produced.

Keeping it deterministic means the same input always yields the same citation,
which is exactly what an evaluator wants to re-verify.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Tuple

_DATA_PATH = Path(__file__).resolve().parent / "regulations.json"

# Minimal issue_type → canonical issue-tag aliases (the LLM mostly emits the
# enum already; this only catches the common drifts).
_TAG_ALIASES: Dict[str, str] = {
    "霸王条款": "不公平",
    "显失公平": "不公平",
    "权利义务不对等": "不公平",
    "歧义": "模糊",
    "表述不清": "模糊",
    "约定不明": "模糊",
    "条款缺失": "缺失",
    "漏项": "缺失",
    "违反法律": "违法",
    "违反强制性规定": "违法",
    "无效条款": "违法",
    "违约责任不对等": "违约不对等",
    "违约金畸高": "违约不对等",
}


def _norm(s: Any) -> str:
    if not s:
        return ""
    return unicodedata.normalize("NFKC", str(s)).strip()


def _canon_tag(s: str) -> str:
    n = _norm(s)
    return _TAG_ALIASES.get(n, n)


@lru_cache(maxsize=1)
def load_regulations() -> Tuple[Dict[str, Any], ...]:
    """Load and cache the law-article library (immutable tuple of dicts)."""
    obj = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    return tuple(obj.get("clauses", []))


def search(issue_type: str, query_text: str, k: int = 2) -> List[Tuple[Dict[str, Any], float]]:
    """Return up to ``k`` (article, score) matches, best first.

    Score = 3 × issue-tag match + keyword overlap count. Only "confident"
    matches are returned (tag match + ≥1 keyword hit, or ≥2 keyword hits) so
    we never ground a finding to an unrelated statute.
    """
    it = _canon_tag(issue_type)
    if it in ("", "无问题"):
        return []
    q = _norm(query_text)

    scored: List[Tuple[Dict[str, Any], float, int, int]] = []
    for entry in load_regulations():
        tags = {_canon_tag(t) for t in entry.get("issue_tags", [])}
        tag_match = 1 if it in tags else 0
        kw_hits = sum(1 for kw in entry.get("keywords", []) if kw and _norm(kw) in q)
        # Contract issue tags are broad buckets (不公平 / 模糊 / …) shared by
        # many articles, so a bare tag match without any keyword evidence is
        # not confident enough — unlike the safety domain where tags are
        # already hazard-specific.
        if kw_hits == 0:
            continue
        if tag_match == 0 and kw_hits < 2:
            continue
        score = tag_match * 3 + kw_hits
        scored.append((entry, float(score), tag_match, kw_hits))

    # Sort by score, then prefer tag matches, then by id for stable output.
    scored.sort(key=lambda t: (-t[1], -t[2], t[0].get("id", "")))
    return [(e, s) for e, s, _t, _k in scored[:k]]


_REASONING_RE = re.compile(r"(推理链[:：].*)$", re.S)


def _reasoning_tail(legal_basis: Any) -> str:
    """Preserve any "推理链：…" the LLM produced so grounding doesn't lose it."""
    m = _REASONING_RE.search(_norm(legal_basis))
    return m.group(1).strip() if m else ""


def format_citation(entry: Dict[str, Any]) -> str:
    article = entry.get("article", "")
    sep = f"{article}——" if article else ""
    return f"《{entry.get('law', '')}》{sep}{entry.get('excerpt', '')}".strip()


def ground_clause_citations(clauses: List[Dict[str, Any]], k: int = 2,
                            semantic_fallback: bool = True) -> int:
    """Ground each clause's citation in place. Returns the number grounded.

    For every clause with a confident match we set ``clause['citations']`` to a
    list of structured refs and rewrite ``legal_basis`` to a real, verifiable
    citation (keeping any "推理链" tail). Clauses without a confident match keep
    their original ``legal_basis`` and get an empty ``citations`` list.
    """
    grounded = 0
    for c in clauses:
        if not isinstance(c, dict):
            continue
        c.setdefault("citations", [])
        issue = c.get("issue_type", "")
        query = " ".join(
            str(c.get(f, "") or "")
            for f in ("clause_title", "explanation", "original_text", "issue_type")
        )
        hits = search(issue, query, k=k)
        match_kind = "keyword"
        if not hits and semantic_fallback:
            try:
                from .rag_index import semantic_search

                hits = semantic_search(issue, query, k=k)
                match_kind = "semantic"
            except Exception:  # noqa: BLE001 - 语义兜底失败不影响关键词路径
                hits = []
        if not hits:
            continue

        c["citations"] = [
            {
                "law": e.get("law", ""),
                "article": e.get("article", ""),
                "topic": e.get("topic", ""),
                "excerpt": e.get("excerpt", ""),
                "score": round(score, 2),
                "match": match_kind,
            }
            for e, score in hits
        ]
        primary = hits[0][0]
        grounded_basis = f"依据：{format_citation(primary)}"
        tail = _reasoning_tail(c.get("legal_basis"))
        c["legal_basis"] = f"{grounded_basis}；{tail}" if tail else grounded_basis
        grounded += 1
    return grounded


__all__ = [
    "load_regulations",
    "search",
    "format_citation",
    "ground_clause_citations",
]
