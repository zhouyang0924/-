"""Runtime knowledge-graph index + finding-to-subgraph matcher.

Companion to :mod:`app.knowledge.regulation_index`. Where law grounding proves
*which statute* a finding cites, this module proves the **knowledge graph
actually participates in the研判**: each detected risk clause is mapped to real
graph nodes (``kg.json``) and the curated relations are traversed into a hit
subgraph — ``合同类型 -HAS_RISK-> 风险条款 -CAUSES-> 法律后果`` and
``风险条款 -REQUIRES-> 应对措施``.

Everything is deterministic and offline (tag + keyword matching, no vectors, no
LLM) so a reviewer can re-verify the same input always yields the same subgraph.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_DATA_PATH = Path(__file__).resolve().parent / "kg.json"


@dataclass(frozen=True)
class KgData:
    nodes: Dict[str, Dict[str, str]]
    relations: Tuple[Tuple[str, str, str], ...]
    relation_labels: Dict[str, str]
    categories: Tuple[Dict[str, Any], ...]
    total_nodes: int


@lru_cache(maxsize=1)
def load_kg() -> KgData:
    """Load and cache the runtime knowledge graph (immutable view)."""
    obj = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    nodes = obj["nodes"]
    return KgData(
        nodes=nodes,
        relations=tuple(tuple(r) for r in obj.get("relations", [])),
        relation_labels=dict(obj.get("relation_labels", {})),
        categories=tuple(obj.get("categories", [])),
        total_nodes=int(obj.get("total_nodes", len(nodes))),
    )


# issue_type drift → canonical tag (mirrors regulation_index so the two
# knowledge components agree on the same vocabulary).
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

# risk node → {tags: issue_type buckets, keywords: text cues}. Curated for the
# 22 risk-clause nodes so finding text maps deterministically to graph nodes.
_RISK_MATCH: Dict[str, Dict[str, List[str]]] = {
    "risk.format_exemption": {"tags": ["不公平", "违法"], "keywords": ["格式条款", "概不负责", "不承担任何责任", "最终解释权", "免责", "免除责任"]},
    "risk.high_penalty": {"tags": ["违约不对等"], "keywords": ["违约金", "日千分之", "罚款", "赔偿金", "畸高", "过高"]},
    "risk.deposit_over_limit": {"tags": ["违法", "违约不对等"], "keywords": ["定金", "百分之二十", "20%", "订金"]},
    "risk.unilateral_rescission": {"tags": ["不公平", "违约不对等"], "keywords": ["单方解除", "随时解除", "无需通知", "无条件解除", "提前收回"]},
    "risk.auto_renewal": {"tags": ["不公平"], "keywords": ["自动续约", "自动延长", "视为同意", "默认续期"]},
    "risk.vague_standard": {"tags": ["模糊"], "keywords": ["验收标准", "标准不明", "视情况", "酌情", "另行协商", "质量标准"]},
    "risk.payment_vague": {"tags": ["模糊"], "keywords": ["付款时间", "支付方式", "尾款", "结算", "付款条件", "分期"]},
    "risk.jurisdiction_trap": {"tags": ["不公平"], "keywords": ["管辖", "仲裁", "法院", "争议解决", "所在地"]},
    "risk.ip_overbroad": {"tags": ["不公平"], "keywords": ["知识产权", "著作权", "版权", "成果归属", "专利"]},
    "risk.probation_illegal": {"tags": ["违法"], "keywords": ["试用期", "延长试用", "二次试用", "转正"]},
    "risk.wage_below_floor": {"tags": ["违法"], "keywords": ["试用期工资", "百分之八十", "80%", "最低工资"]},
    "risk.employee_penalty_illegal": {"tags": ["违法"], "keywords": ["离职赔偿", "跳槽", "辞职违约金", "扣押工资", "押金"]},
    "risk.noncompete_no_pay": {"tags": ["不公平", "缺失"], "keywords": ["竞业限制", "竞业禁止", "经济补偿", "保密义务"]},
    "risk.interest_over_cap": {"tags": ["违法"], "keywords": ["利率", "利息", "月息", "LPR", "四倍", "复利", "砍头息"]},
    "risk.rent_unilateral_raise": {"tags": ["不公平"], "keywords": ["涨租", "调价", "单方调整", "租金上调"]},
    "risk.deposit_refund_unclear": {"tags": ["模糊"], "keywords": ["押金", "退还", "扣除", "保证金"]},
    "risk.sublease_unclear": {"tags": ["模糊"], "keywords": ["转租", "分租", "第三人使用"]},
    "risk.liability_cap_onesided": {"tags": ["不公平"], "keywords": ["责任上限", "赔偿限额", "责任限制", "最高赔偿"]},
    "risk.confidentiality_unlimited": {"tags": ["不公平"], "keywords": ["保密期限", "永久保密", "无限期", "保密范围"]},
    "risk.force_majeure_narrow": {"tags": ["不公平"], "keywords": ["不可抗力"]},
    "risk.right_waiver": {"tags": ["不公平", "违法"], "keywords": ["放弃", "不得主张", "诉权", "弃权", "不得起诉"]},
    "risk.missing_essentials": {"tags": ["缺失"], "keywords": ["未约定", "没有约定", "缺少", "漏项", "必备条款"]},
}

# overall_fairness free text → fairness node. Checked in order so "明显不公平"
# hits the *clearly one-sided* node before the bare "公平" substring can match.
_FAIRNESS_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("严重",), "fair.severe"),
    (("明显",), "fair.clear"),
    (("不公平", "失衡"), "fair.clear"),
    (("略", "稍", "偏"), "fair.slight"),
    (("公平", "均衡", "对等"), "fair.balanced"),
)

# Cap risks matched per finding so one clause can't explode the subgraph.
_MAX_RISKS_PER_CLAUSE = 4


def _norm(s: Any) -> str:
    if not s:
        return ""
    return unicodedata.normalize("NFKC", str(s)).strip()


def _canon_tag(s: Any) -> str:
    n = _norm(s)
    return _TAG_ALIASES.get(n, n)


def match_risks(issue_type: str, text: str, k: int = _MAX_RISKS_PER_CLAUSE) -> List[str]:
    """Map a finding to risk-clause node ids (deterministic, best first).

    Keyword hits take precedence; an issue_type tag is a weaker signal used to
    pick representative risks only when no keyword matched. Returns ``[]`` for
    a non-issue finding so the subgraph stays empty.
    """
    it = _canon_tag(issue_type)
    if it in ("", "无问题"):
        return []
    t = _norm(text)

    cands: List[Tuple[str, int, int]] = []
    for rid, m in _RISK_MATCH.items():
        tags = {_canon_tag(x) for x in m.get("tags", [])}
        tag = 1 if it in tags else 0
        kw = sum(1 for w in m.get("keywords", []) if w and _norm(w) in t)
        if tag or kw:
            cands.append((rid, tag, kw))

    kw_cands = [c for c in cands if c[2] >= 1]
    if kw_cands:
        kw_cands.sort(key=lambda c: (-(c[1] * 2 + c[2]), c[0]))
        return [c[0] for c in kw_cands[:k]]
    # No keyword evidence — fall back to representative tag-matched risks.
    tag_cands = sorted((c for c in cands if c[1]), key=lambda c: c[0])
    return [c[0] for c in tag_cands[:2]]


def match_fairness_node(overall_fairness: Any) -> Optional[str]:
    """Map the free-text ``overview.overall_fairness`` to a fairness node."""
    t = _norm(overall_fairness)
    if not t:
        return None
    for cues, node in _FAIRNESS_RULES:
        if any(c in t for c in cues):
            return node
    return None


def _edge(data: KgData, src: str, rel: str, dst: str) -> Dict[str, str]:
    n = data.nodes
    return {
        "source": src,
        "source_label": n.get(src, {}).get("label", src),
        "source_category": n.get(src, {}).get("category", ""),
        "relation": rel,
        "relation_label": data.relation_labels.get(rel, rel),
        "target": dst,
        "target_label": n.get(dst, {}).get("label", dst),
        "target_category": n.get(dst, {}).get("category", ""),
    }


def _clause_subgraph(data: KgData, risk_set: set[str]) -> List[Dict[str, str]]:
    """Traverse relations touching ``risk_set`` into ordered edge dicts.

    Iterates relations in file order for a stable, reproducible subgraph:
    incoming ``HAS_RISK`` (contract type→risk), outgoing ``CAUSES``
    (risk→consequence) and ``REQUIRES`` (risk→measure).
    """
    if not risk_set:
        return []
    edges: List[Dict[str, str]] = []
    for src, rel, dst in data.relations:
        touch = (
            (rel == "HAS_RISK" and dst in risk_set)
            or (rel == "CAUSES" and src in risk_set)
            or (rel == "REQUIRES" and src in risk_set)
        )
        if touch:
            edges.append(_edge(data, src, rel, dst))
    return edges


def match_kg_for_clauses(
    clauses: List[Dict[str, Any]],
    overall_fairness: Optional[str] = None,
) -> Dict[str, Any]:
    """Attach a per-clause ``kg_path`` (in place) and return a task-level summary.

    The summary carries the hit subgraph (matched nodes by category + the
    deduped relations) plus ``matched_count`` / ``total_nodes`` so the UI can
    show "命中 N / 56" instead of a static infographic.
    """
    data = load_kg()
    matched_ids: set[str] = set()
    all_edges: List[Dict[str, str]] = []
    seen_edge: set[Tuple[str, str, str]] = set()

    for c in clauses:
        if not isinstance(c, dict):
            continue
        issue = c.get("issue_type", "")
        text = " ".join(
            str(c.get(f, "") or "")
            for f in ("clause_title", "explanation", "original_text", "issue_type")
        )
        risks = match_risks(issue, text)
        edges = _clause_subgraph(data, set(risks))
        c["kg_path"] = edges
        matched_ids.update(risks)
        for e in edges:
            matched_ids.add(e["source"])
            matched_ids.add(e["target"])
            key = (e["source"], e["relation"], e["target"])
            if key not in seen_edge:
                seen_edge.add(key)
                all_edges.append(e)

    fairness_node = match_fairness_node(overall_fairness)
    if fairness_node and fairness_node in data.nodes:
        matched_ids.add(fairness_node)

    cat_order = {c.get("raw"): i for i, c in enumerate(data.categories)}
    matched_nodes = [
        {"id": nid, "label": data.nodes[nid]["label"], "category": data.nodes[nid]["category"]}
        for nid in matched_ids
        if nid in data.nodes
    ]
    matched_nodes.sort(key=lambda n: (cat_order.get(n["category"], 99), n["id"]))

    counts_by_category: List[Dict[str, Any]] = []
    for cat in data.categories:
        raw = cat.get("raw")
        total = sum(1 for v in data.nodes.values() if v.get("category") == raw)
        m = sum(1 for n in matched_nodes if n["category"] == raw)
        counts_by_category.append(
            {"key": cat.get("key"), "label": cat.get("label"), "matched": m, "total": total}
        )

    return {
        "total_nodes": data.total_nodes,
        "matched_count": len(matched_nodes),
        "matched_nodes": matched_nodes,
        "relations": all_edges,
        "counts_by_category": counts_by_category,
    }


__all__ = ["load_kg", "match_risks", "match_fairness_node", "match_kg_for_clauses", "KgData"]
