"""Pydantic models exposed by the FastAPI routers.

The contract-review domain models live here too — kept in one place so
the analyzer (``app.analyzers.contract_review``) and the routers
(``app.routers.tasks`` etc.) agree on the wire shape.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# Keys we stash inside ``Task.result_contract`` purely as server-side
# bookkeeping. They MUST be stripped from any payload that leaves the
# backend so the frontend / share viewers don't render them by accident
# and so they can't be relied on by external integrations.
INTERNAL_RESULT_CONTRACT_KEYS = frozenset({
    # Set by the rerun handler before wiping result_contract; lets the
    # pipeline pick the user's chosen perspective back up after the
    # wipe. See app.routers.tasks._extract_user_party_role.
    "_pending_user_role",
})


def _public_result_contract(rc: Any) -> dict[str, Any]:
    """Strip server-only sentinel keys from a ``result_contract`` dict."""
    if not isinstance(rc, dict):
        return {}
    return {k: v for k, v in rc.items() if k not in INTERNAL_RESULT_CONTRACT_KEYS}


# ---------------------------------------------------------------------------
# Contract review domain
# ---------------------------------------------------------------------------


# Severity tag attached to risk findings. Frontend uses these strings
# directly for chip colour / sort order.
Severity = Literal["高", "中", "低", "无"]


class Party(BaseModel):
    """One signer / counterparty on the contract."""

    name: str = ""                       # e.g. "北京 XX 科技有限公司" / "张三"
    role: str = ""                       # 甲方 / 乙方 / 出租人 / 承租人 / 雇主 / 雇员 / ...
    nature: str | None = None            # 自然人 / 法人 / 个体户 / ...
    is_user: bool = False                # marked by the user as "this is me"


class ContractOverview(BaseModel):
    """Top-level facts about the contract — used for the at-a-glance card."""

    contract_type: str = ""              # 房屋租赁 / 劳动 / 借款 / 服务 / NDA / ...
    parties: list[Party] = []
    contract_value: str | None = None    # "月租 5000 元" / "总价 12 万元"
    contract_period: str | None = None   # "2025-01-01 至 2026-12-31"
    governing_law: str = "中华人民共和国法律"
    jurisdiction: str | None = None      # 管辖法院 / 仲裁机构
    signing_date: str | None = None
    effective_date: str | None = None

    tldr: str = ""                       # 一句话总评（含具体依据）
    overall_fairness: str = ""           # 公平 / 略偏甲方 / 明显偏乙方 / ...
    risk_count_high: int = 0
    risk_count_medium: int = 0
    missing_count: int = 0


class ClauseCitation(BaseModel):
    """A statute reference grounded against the local 法律条文要点库.

    Populated by ``app.knowledge.regulation_index.ground_clause_citations`` so
    every cited article is verifiable (real law + article + excerpt) rather
    than a free-text citation the LLM might hallucinate.
    """

    law: str = ""                        # 法律名称，如 "中华人民共和国民法典"
    article: str = ""                    # 条文序号，如 "第585条"
    topic: str = ""                      # 条文主题提示
    excerpt: str = ""                    # 条文要点（概括表述）
    score: float = 0.0                   # 检索匹配分（调试/排序用）
    match: str = "keyword"               # 召回方式：keyword（关键词+tag）/ semantic（RAG 语义兜底）


class KgEdge(BaseModel):
    """One traversed relation in the hit subgraph (合同类型→风险→后果/措施).

    Populated by ``app.knowledge.kg_index.match_kg_for_clauses`` so the graph
    genuinely participates in the analysis: each edge ties two real KG nodes
    together via a curated relation, with Chinese labels for direct UI
    rendering.
    """

    source: str = ""                     # 起点节点 id，如 risk.high_penalty
    source_label: str = ""               # 起点中文标签
    source_category: str = ""            # 起点所属类别（原始 key）
    relation: str = ""                   # 关系类型，如 CAUSES / REQUIRES
    relation_label: str = ""             # 关系中文标签
    target: str = ""                     # 终点节点 id
    target_label: str = ""               # 终点中文标签
    target_category: str = ""            # 终点所属类别


class KgNodeRef(BaseModel):
    """A knowledge-graph node hit by the current contract."""

    id: str = ""
    label: str = ""
    category: str = ""                   # 原始类别 key，如 risk_clauses / measures


class KgCategoryStat(BaseModel):
    """Per-category 命中 N / 总 M for the overview panel."""

    key: str = ""                        # 展示用 key，对齐前端分组
    label: str = ""
    matched: int = 0
    total: int = 0


class KgMatch(BaseModel):
    """Task-level knowledge-graph hit summary persisted in result_contract.

    Lets the frontend render the *actual* nodes this contract lit up (命中子图)
    against the full graph. Default empty so it's fully backward-compatible.
    """

    total_nodes: int = 0
    matched_count: int = 0
    matched_nodes: list[KgNodeRef] = []
    relations: list[KgEdge] = []
    counts_by_category: list[KgCategoryStat] = []


class ClauseAnalysis(BaseModel):
    """A single clause-level finding."""

    clause_number: str = ""              # "第 5 条" / "5.2"
    clause_title: str | None = None      # "违约责任"
    original_text: str = ""              # 原文摘录（限长，便于 UI 展示）

    # 风险类型: 不公平 / 模糊 / 缺失 / 违法 / 违约不对等 / 无问题
    issue_type: str = "无问题"
    severity: Severity = "无"
    explanation: str = ""                # 给非法律背景用户讲明白
    suggested_revision: str | None = None  # 建议改写文本（可直接复制）
    legal_basis: str | None = None       # 法律依据：民法典 第 X 条 / 劳动合同法 第 Y 条
    # 接地后的结构化法条引用（可点开核验）；默认空，向后兼容。
    citations: list[ClauseCitation] = []
    # 命中的知识图谱推理链路（风险→后果/措施）；默认空，向后兼容。
    kg_path: list[KgEdge] = []


class MissingClause(BaseModel):
    """A clause that this contract type *should* have but doesn't."""

    clause_name: str = ""                # "押金退还期限" / "续租通知期"
    why_needed: str = ""                 # 为什么应该有
    suggested_text: str | None = None    # 建议补充原文
    severity: Severity = "中"


class ContractAnalysisResult(BaseModel):
    """Full payload persisted into ``Task.result_contract``."""

    overview: ContractOverview = Field(default_factory=ContractOverview)
    clauses: list[ClauseAnalysis] = []
    missing_clauses: list[MissingClause] = []
    summary: str = ""                    # 给用户的最终建议（500-800 字）
    # 任务级知识图谱命中汇总（命中子图 + 命中 N/56）；默认空，向后兼容。
    kg_match: KgMatch = Field(default_factory=KgMatch)


# ---------------------------------------------------------------------------
# Figure / image attachments (rare for contracts, but supported for
# floor plans, equipment lists, stamped pages, etc.)
# ---------------------------------------------------------------------------


class FigureAnalysis(BaseModel):
    """LLM-generated short caption for a contract attachment image."""

    what_shows: str = ""
    relevance: str = ""
    key_insight: str = ""
    importance: str = "辅助"


class FigureMeta(BaseModel):
    number: int
    caption: str = ""
    page: int = 0
    file_name: str
    width: int = 0
    height: int = 0
    rendered: bool = False
    analysis: Optional[FigureAnalysis] = None


# ---------------------------------------------------------------------------
# Task wrappers — what the routers actually return
# ---------------------------------------------------------------------------


class TaskBrief(BaseModel):
    """Lightweight row used by the history list."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    file_type: str
    status: str
    created_at: datetime
    updated_at: datetime

    # Top-level convenience fields so the history list can render badges
    # without re-loading the full payload for every row.
    contract_type: str | None = None
    has_contract_review: bool = False     # True once the analyzer wrote anything
    risk_count_high: int = 0
    risk_count_medium: int = 0
    missing_count: int = 0

    # User-applied organisation.
    tags: list[str] = []
    starred: bool = False


class TaskDetail(TaskBrief):
    """Full task payload for the result page."""

    original_text: str = ""
    error_msg: str = ""
    progress: dict[str, Any] = {}
    result_figures: list[FigureMeta] = []
    result_contract: dict[str, Any] = {}

    @field_validator("result_contract", mode="before")
    @classmethod
    def _scrub_internal_keys(cls, v: Any) -> dict[str, Any]:
        # Strip server-only sentinel keys (e.g. _pending_user_role) before
        # the payload ever leaves the backend.
        return _public_result_contract(v)


class CreateTaskResponse(BaseModel):
    id: str
    status: str
    deduped: bool = False


class ShareInfo(BaseModel):
    share_token: str | None


class SharedTask(BaseModel):
    """Public read-only payload exposed at /api/share/{token}.

    Deliberately excludes ``original_text`` and ``error_msg`` — contracts
    are sensitive and a shared link should only surface the analysis, not
    the original document content.
    """

    id: str
    filename: str
    file_type: str
    created_at: datetime
    contract_type: str | None = None
    has_contract_review: bool = False
    risk_count_high: int = 0
    risk_count_medium: int = 0
    missing_count: int = 0
    result_figures: list[FigureMeta] = []
    result_contract: dict[str, Any] = {}

    @field_validator("result_contract", mode="before")
    @classmethod
    def _scrub_internal_keys(cls, v: Any) -> dict[str, Any]:
        return _public_result_contract(v)


class HealthResponse(BaseModel):
    status: str
    deepseek_configured: bool
    version: str


# ---------------------------------------------------------------------------
# User accounts (P0-1)
# ---------------------------------------------------------------------------


class UserPublic(BaseModel):
    """The slice of ``User`` that's safe to show clients. Crucially excludes
    ``hashed_password`` so it can never leak into a response by accident."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    display_name: str = ""
    is_active: bool = True
    created_at: datetime


class RegisterRequest(BaseModel):
    """Body for POST /api/auth/register.

    Pydantic does the basic shape check; route handler is the one that
    enforces the business rules (email lowercased / uniqueness / password
    strength) so error messages can be friendly Chinese strings instead
    of raw validation errors.
    """

    email: str
    password: str
    display_name: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    """Returned by /register and /login. The frontend stores ``token`` in
    localStorage and sends it on every subsequent request."""

    token: str
    user: UserPublic


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str
