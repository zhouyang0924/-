"""法规库语义检索 —— 混合检索的「语义兜底」分支。

复用 foundation 的 rag_engine（已 vendor 在同目录），把法律条文要点库
（regulations.json）建成 TF-IDF / embedding 索引。当 regulation_index 的
关键词 + tag 检索漏召时，由本模块做语义补召回，提高接地覆盖率。

- 默认 TF-IDF：确定性、离线、可复现（eval 友好）。
- 配 EMBED_API_KEY 后 rag_engine 自动升级真实 embedding；失败回退 TF-IDF。

来源：foundation/rag_engine.py（vendored，保持与上游一致便于同步）。
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, List, Tuple

from . import rag_engine
from .regulation_index import _canon_tag, _norm, load_regulations


def _doc_text(entry: Dict[str, Any]) -> str:
    """把一条法条拼成可检索文本（含主题/要点/关键词/标签）。"""
    parts = [
        entry.get("law", ""),
        entry.get("article", ""),
        entry.get("topic", ""),
        entry.get("excerpt", ""),
        " ".join(entry.get("keywords", []) or []),
        " ".join(entry.get("issue_tags", []) or []),
    ]
    return " ".join(p for p in parts if p)


@lru_cache(maxsize=1)
def _engine() -> "rag_engine.RagEngine":
    # chunk_size 设大，确保每条法条是一个整块（doc_id=法条 id，不被切碎）。
    eng = rag_engine.RagEngine(chunk_size=800, overlap=0)
    for entry in load_regulations():
        eng.add(entry.get("id", ""), _doc_text(entry))
    eng.build()
    return eng


@lru_cache(maxsize=1)
def _id_map() -> Dict[str, Dict[str, Any]]:
    return {e.get("id", ""): e for e in load_regulations()}


def semantic_search(
    issue_type: str, query_text: str, k: int = 2, min_score: float = 0.03
) -> List[Tuple[Dict[str, Any], float]]:
    """语义检索法条，返回 up to k 个 (entry, score)，best first。

    与 regulation_index.search 的关键词检索互补：本函数靠 TF-IDF / embedding
    语义相似度召回，不要求字面关键词命中。命中后同 issue_type 标签的结果优先。
    """
    q = _norm(query_text)
    if not q:
        return []
    eng = _engine()
    hits = eng.retrieve(q, k=max(k * 3, 6))
    idm = _id_map()
    it = _canon_tag(issue_type)

    out: List[Tuple[Dict[str, Any], float]] = []
    for score, chunk in hits:
        if score < min_score:
            continue
        entry = idm.get(chunk.doc_id)
        if entry is not None:
            out.append((entry, float(score)))

    if it and it not in ("", "无问题"):
        out.sort(
            key=lambda es: (
                0 if it in {_canon_tag(t) for t in es[0].get("issue_tags", [])} else 1,
                -es[1],
            )
        )
    else:
        out.sort(key=lambda es: -es[1])
    return out[:k]


__all__ = ["semantic_search"]
