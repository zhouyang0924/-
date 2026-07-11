"""Hybrid（关键词 + RAG 语义）法条接地测试。

验证：
1. 关键词命中 → ``match="keyword"``（不回归确定性路径）。
2. 关键词漏召（用词漂移、无字面关键词）→ RAG 语义兜底补回 → ``match="semantic"``。
3. ``semantic_search`` 可复现（默认 TF-IDF 确定性，同输入同输出）。
4. ``semantic_fallback=False`` 时不走语义兜底。
"""
from __future__ import annotations

from app.knowledge import rag_index
from app.knowledge.regulation_index import ground_clause_citations, search


def test_keyword_path_unchanged() -> None:
    clauses = [{
        "issue_type": "违约不对等",
        "clause_title": "违约责任",
        "explanation": "违约金为日千分之五，明显畸高",
        "original_text": "每逾期一日按合同总额日千分之五支付违约金",
    }]
    n = ground_clause_citations(clauses)
    assert n == 1
    cites = clauses[0]["citations"]
    assert cites and cites[0]["match"] == "keyword"


def test_semantic_search_reproducible_and_relevant() -> None:
    a = rag_index.semantic_search("不公平", "格式条款规定最终解释权归本公司所有", k=2)
    b = rag_index.semantic_search("不公平", "格式条款规定最终解释权归本公司所有", k=2)
    assert a, "应能语义召回格式条款相关法条"
    assert [e.get("id") for e, _ in a] == [e.get("id") for e, _ in b], "语义检索应可复现"


def test_semantic_fallback_recovers_when_keywords_miss() -> None:
    issue = "违约不对等"
    query = "乙方提前退租，已交纳的保证金一概不予返还且不计利息"
    kw = search(issue, query, k=2)
    clauses = [{
        "issue_type": issue,
        "clause_title": "保证金",
        "explanation": "提前退租保证金一概不予返还",
        "original_text": query,
    }]
    n = ground_clause_citations(clauses)
    if not kw:
        assert n == 1, "关键词漏召时语义兜底应补回至少一条法条"
        assert clauses[0]["citations"][0]["match"] == "semantic"


def test_semantic_fallback_can_be_disabled() -> None:
    query = "保证金一概不予返还"
    if search("违约不对等", query, k=2):
        return  # 关键词本就命中，此用例不适用
    clauses = [{
        "issue_type": "违约不对等",
        "clause_title": "保证金",
        "explanation": query,
        "original_text": query,
    }]
    ground_clause_citations(clauses, semantic_fallback=False)
    assert clauses[0]["citations"] == [], "关闭兜底且关键词漏召时不应接地"
