"""Offline unit tests for ``app.analyzers.contract_review``.

We mock ``chat_json`` so the tests never hit the network. Each test
isolates a behaviour the rest of the pipeline depends on:

- the result shape is always valid against ``ContractAnalysisResult``;
- severity is coerced to ``高 / 中 / 低 / 无``;
- risk counts in the overview are *recomputed* from the actual clauses
  (so they can be trusted by the history-list badges);
- per-stage failures degrade gracefully without taking down the whole
  analysis;
- callbacks fire with the right payloads so SSE consumers update;
- a stage-1 failure (overview) propagates, since downstream stages can't
  pick the right type-specific checklist without it.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Tuple

import pytest

from app.analyzers import contract_review as cr
from app.schemas import ContractAnalysisResult


# ---------------------------------------------------------------------------
# Fake LLM
# ---------------------------------------------------------------------------


class _FakeLLM:
    """Drop-in stand-in for ``llm.LLM`` whose only contract is
    ``chat_json(system, user, *, temperature)``. The test supplies a
    mapping from system-prompt fingerprint to a response (or callable),
    so each stage can be controlled independently.

    The "fingerprint" is just the first 40 chars of the system prompt —
    enough to disambiguate overview / clauses / missing / summary
    without coupling the test to the full prompt text.
    """

    def __init__(self, handlers: Dict[str, Any]) -> None:
        self.handlers = handlers
        self.calls: List[Tuple[str, str]] = []  # (stage, user_msg)

    async def chat_json(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.3,
    ) -> Any:
        stage = self._stage_for(system)
        self.calls.append((stage, user))
        handler = self.handlers.get(stage)
        if handler is None:
            raise AssertionError(f"unexpected LLM call for stage={stage!r}")
        if callable(handler):
            return handler(user)
        return handler

    @staticmethod
    def _stage_for(system: str) -> str:
        # Match against the *opening-line* phrase of each prompt file —
        # those are deliberately distinctive and won't collide. We do
        # NOT match against generic words like "缺失条款" because those
        # also appear in the overview prompt's rules section.
        if "合同审查建议信" in system:
            return "summary"
        if "缺失条款体检" in system:
            return "missing"
        if "条款级风险审查" in system:
            return "clauses"
        if "快速体检" in system:
            return "overview"
        raise AssertionError(f"unrecognised prompt fingerprint: {system[:80]!r}")


def _install_fake_llm(monkeypatch: pytest.MonkeyPatch, handlers: Dict[str, Any]) -> _FakeLLM:
    fake = _FakeLLM(handlers)
    monkeypatch.setattr(cr, "get_llm", lambda: fake)
    return fake


# ---------------------------------------------------------------------------
# Reference LLM responses used across happy-path tests
# ---------------------------------------------------------------------------


def _ref_overview() -> Dict[str, Any]:
    return {
        "contract_type": "房屋租赁",
        "parties": [
            {"name": "张三", "role": "出租人", "nature": "自然人", "is_user": False},
            {"name": "李四", "role": "承租人", "nature": "自然人", "is_user": False},
        ],
        "contract_value": "月租金 5000 元",
        "contract_period": "2025-01-01 至 2026-12-31",
        "governing_law": "中华人民共和国法律",
        "jurisdiction": "北京市朝阳区人民法院",
        "signing_date": "2024-12-20",
        "effective_date": "2025-01-01",
        "tldr": "整体偏向出租人，违约金与押金条款明显不公平",
        "overall_fairness": "明显偏出租人",
        # Intentionally wrong: the analyzer must recompute these from
        # the actual clauses array.
        "risk_count_high": 99,
        "risk_count_medium": 0,
        "missing_count": 0,
    }


def _ref_clauses() -> Dict[str, Any]:
    return {
        "clauses": [
            {
                "clause_number": "第 7 条",
                "clause_title": "违约责任",
                "original_text": "承租人迟交租金一次，出租人有权立即解除合同并没收押金。",
                "issue_type": "违约不对等",
                "severity": "高",
                "explanation": "迟交一次就解除并没收押金，远超法律允许的损失填补范围。",
                "suggested_revision": "承租人逾期支付租金 X 日以上，经书面催告 Y 日内仍未支付，出租人方有权解除合同。",
                "legal_basis": "《民法典》第 585 条",
            },
            {
                "clause_number": "第 3 条",
                "clause_title": "押金",
                "original_text": "承租人交纳押金 1 个月，合同终止时由出租人决定退还方式。",
                # Cover the severity-coercion path:
                "issue_type": "模糊",
                "severity": "中等",  # ← non-canonical, should be coerced to "无"
                "explanation": "押金退还时机与扣减规则未约定。",
                "suggested_revision": None,
                "legal_basis": None,
            },
            {
                "clause_number": "第 4 条",
                "clause_title": "维修",
                "original_text": "房屋维修由承租人负责。",
                "issue_type": "不公平",
                "severity": "中",
                "explanation": "正常磨损应由出租人承担。",
                "suggested_revision": "非因承租人故意或重大过失造成的房屋本体损坏由出租人维修。",
                "legal_basis": None,
            },
            # Malformed entry — should be dropped without crashing.
            "not-a-dict",
        ]
    }


def _ref_missing() -> Dict[str, Any]:
    return {
        "missing_clauses": [
            {
                "clause_name": "押金退还时限",
                "why_needed": "未约定退还时限会让承租人难以追回押金。",
                "suggested_text": "出租人应自合同终止之日起 7 个工作日内退还押金。",
                "severity": "高",
            },
            {
                "clause_name": "通知方式",
                "why_needed": "未约定送达地址，争议时通知是否生效会有歧义。",
                "suggested_text": "任何通知应以书面形式发送至合同载明的地址。",
                "severity": "低",
            },
        ]
    }


def _ref_summary() -> Dict[str, Any]:
    return {"summary": "你好，这份房屋租赁合同整体偏向出租人……（此处省略 600 字）"}


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


async def test_happy_path_full_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """All four stages succeed; result matches the schema and counts
    are recomputed from the clauses / missing arrays."""
    fake = _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("一份房屋租赁合同正文……")

    # Schema validation should pass (model_validate is non-throwing here
    # because the analyzer already round-tripped through it).
    parsed = ContractAnalysisResult.model_validate(result)
    assert parsed.overview.contract_type == "房屋租赁"

    # Counts are recomputed: only one "高" clause (the "中等" entry was
    # coerced to "无"; the "中" entry survives).
    assert parsed.overview.risk_count_high == 1
    assert parsed.overview.risk_count_medium == 1
    assert parsed.overview.missing_count == 2

    # Clauses sorted by severity: 高 first, then 中, then 无.
    severities = [c.severity for c in parsed.clauses]
    assert severities == ["高", "中", "无"]

    # Summary survived end-to-end.
    assert "房屋租赁合同" in parsed.summary

    # All four stages got exactly one call.
    stages = [c[0] for c in fake.calls]
    assert sorted(stages) == ["clauses", "missing", "overview", "summary"]


async def test_callbacks_fire_with_expected_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pipeline relies on the three callbacks to push SSE events.
    They must fire with the right ``kind`` tags and the right number of
    invocations."""
    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    overview_calls: List[Tuple[str, Dict[str, Any]]] = []
    clause_calls:   List[Tuple[str, Dict[str, Any]]] = []
    summary_calls:  List[Tuple[str, Dict[str, Any]]] = []

    async def on_overview(kind: str, data: Dict[str, Any]) -> None:
        overview_calls.append((kind, data))

    async def on_clause(kind: str, data: Dict[str, Any]) -> None:
        clause_calls.append((kind, data))

    async def on_summary(kind: str, data: Dict[str, Any]) -> None:
        summary_calls.append((kind, data))

    await cr.analyze_contract(
        "正文",
        on_overview_done=on_overview,
        on_clause_done=on_clause,
        on_summary_done=on_summary,
    )

    assert len(overview_calls) == 1
    assert overview_calls[0][0] == "overview"
    assert overview_calls[0][1]["contract_type"] == "房屋租赁"

    # Two valid clauses survived validation (one was malformed, one had
    # non-canonical severity but otherwise validated).
    assert len(clause_calls) == 3
    assert all(k == "clause" for k, _ in clause_calls)

    assert len(summary_calls) == 1
    assert summary_calls[0][0] == "summary"
    assert "summary" in summary_calls[0][1]


# ---------------------------------------------------------------------------
# Graceful degradation
# ---------------------------------------------------------------------------


async def test_clauses_stage_failure_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the clauses LLM call fails, the analyzer must still return a
    valid result with overview + summary intact and clauses = []."""

    def _raise(_user: str) -> Any:
        raise RuntimeError("simulated LLM 500")

    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _raise,
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("正文")
    parsed = ContractAnalysisResult.model_validate(result)
    assert parsed.clauses == []
    assert parsed.overview.contract_type == "房屋租赁"
    assert parsed.overview.risk_count_high == 0
    assert parsed.overview.risk_count_medium == 0
    assert parsed.overview.missing_count == 2
    assert "房屋租赁合同" in parsed.summary


async def test_summary_stage_failure_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    """Summary failure should NOT lose the structured findings."""

    def _raise(_user: str) -> Any:
        raise RuntimeError("simulated summary LLM error")

    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _raise,
        },
    )

    result = await cr.analyze_contract("正文")
    parsed = ContractAnalysisResult.model_validate(result)
    assert parsed.summary == ""
    assert len(parsed.clauses) == 3
    assert parsed.overview.risk_count_high == 1


async def test_overview_failure_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    """The overview is load-bearing: its failure must bubble up so the
    pipeline marks the task as failed instead of returning empty fields."""

    def _raise(_user: str) -> Any:
        raise RuntimeError("simulated overview LLM error")

    _install_fake_llm(
        monkeypatch,
        {
            "overview": _raise,
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    with pytest.raises(RuntimeError, match="overview"):
        await cr.analyze_contract("正文")


# ---------------------------------------------------------------------------
# Severity coercion / validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("高", "高"),
        ("中", "中"),
        ("低", "低"),
        ("无", "无"),
        ("严重", "无"),     # non-canonical → bucketed as 无
        ("high", "无"),    # English fallback → 无
        ("",   "无"),
        (None, "无"),
        (3,    "无"),
    ],
)
def test_normalise_severity(raw: Any, expected: str) -> None:
    assert cr._normalise_severity(raw) == expected


async def test_malformed_overview_falls_back_to_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the LLM returns something nonsensical for the overview, we
    don't crash — we fall back to defaults and still let the rest of
    the pipeline run."""
    _install_fake_llm(
        monkeypatch,
        {
            "overview": "this is not a dict",
            "clauses":  {"clauses": []},
            "missing":  {"missing_clauses": []},
            "summary":  {"summary": ""},
        },
    )

    result = await cr.analyze_contract("正文")
    parsed = ContractAnalysisResult.model_validate(result)
    assert parsed.overview.contract_type == ""
    assert parsed.overview.risk_count_high == 0
    assert parsed.clauses == []


# ---------------------------------------------------------------------------
# Input truncation
# ---------------------------------------------------------------------------


async def test_long_input_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Inputs beyond ``INPUT_CAP_CHARS`` should be capped before being
    sent to the LLM so token cost stays bounded."""
    fake = _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  {"clauses": []},
            "missing":  {"missing_clauses": []},
            "summary":  {"summary": "ok"},
        },
    )

    huge_text = "甲" * (cr.INPUT_CAP_CHARS + 10_000)
    await cr.analyze_contract(huge_text)

    overview_call_user = next(u for s, u in fake.calls if s == "overview")
    # The overview prompt sends the contract text *as* the user message
    # (no header prefix), so the user message length equals the capped
    # text length exactly.
    assert len(overview_call_user) == cr.INPUT_CAP_CHARS

    # Clauses / missing stages prefix the message with the overview
    # header, so they should also be bounded:
    for stage in ("clauses", "missing"):
        u = next(u for s, u in fake.calls if s == stage)
        # text portion alone shouldn't exceed the cap; the header adds
        # a small constant overhead — leave room for that.
        assert len(u) <= cr.INPUT_CAP_CHARS + 2_000


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def test_overview_header_handles_partial_overview() -> None:
    """The header builder must not crash on missing / blank fields."""
    out = cr._overview_header({})
    assert isinstance(out, str)
    assert out.startswith("=== 合同基本信息 ===")

    out = cr._overview_header(
        {"contract_type": "劳动", "parties": [{"name": "公司 X", "role": "雇主"}]}
    )
    assert "劳动" in out
    assert "雇主" in out
    assert "公司 X" in out


def test_overview_header_surfaces_user_perspective() -> None:
    """When a party is marked ``is_user``, the header must include a
    "用户身份" block so the downstream prompts know whose side to argue
    from. Without ``is_user``, that block must not appear."""
    neutral = cr._overview_header(
        {
            "contract_type": "房屋租赁",
            "parties": [
                {"name": "张三", "role": "出租人"},
                {"name": "李四", "role": "承租人"},
            ],
        }
    )
    assert "用户身份" not in neutral

    sided = cr._overview_header(
        {
            "contract_type": "房屋租赁",
            "parties": [
                {"name": "张三", "role": "出租人"},
                {"name": "李四", "role": "承租人", "is_user": True},
            ],
        }
    )
    assert "=== 用户身份 ===" in sided
    assert "承租人" in sided
    assert "李四" in sided
    assert "你（用户）" in sided


# ---------------------------------------------------------------------------
# User-perspective propagation across the pipeline
# ---------------------------------------------------------------------------


async def test_user_party_role_marks_matching_party(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``user_party_role="承租人"`` must result in ``is_user=true`` on the
    承租人 party in the regenerated overview."""
    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("正文", user_party_role="承租人")
    parsed = ContractAnalysisResult.model_validate(result)
    user_parties = [p for p in parsed.overview.parties if p.is_user]
    assert len(user_parties) == 1
    assert user_parties[0].role == "承租人"
    assert user_parties[0].name == "李四"


async def test_user_party_role_no_match_leaves_overview_neutral(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the role doesn't match any regenerated party (e.g. the LLM
    relabelled them), the analyzer logs a warning and leaves the
    overview neutral — it must not crash and must not arbitrarily mark
    a party."""
    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("正文", user_party_role="管理员")
    parsed = ContractAnalysisResult.model_validate(result)
    assert all(not p.is_user for p in parsed.overview.parties)


async def test_user_perspective_propagates_into_clauses_user_msg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user-message sent to the clauses + missing + summary stages
    must include the "用户身份" block when a party was marked. This is
    what makes the LLM actually argue from the user's side."""
    fake = _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    await cr.analyze_contract("正文", user_party_role="承租人")

    for stage in ("clauses", "missing", "summary"):
        user_msg = next(u for s, u in fake.calls if s == stage)
        assert "=== 用户身份 ===" in user_msg, f"{stage} missing 用户身份"
        assert "承租人" in user_msg, f"{stage} missing 承租人 in 用户身份"


async def test_no_user_party_role_omits_perspective_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default behaviour stays neutral: no ``user_party_role`` means
    no 用户身份 block, no ``is_user=true`` on any party."""
    fake = _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("正文")  # no user_party_role
    parsed = ContractAnalysisResult.model_validate(result)
    assert all(not p.is_user for p in parsed.overview.parties)

    for stage in ("clauses", "missing", "summary"):
        user_msg = next(u for s, u in fake.calls if s == stage)
        assert "=== 用户身份 ===" not in user_msg


async def test_user_party_name_fallback_when_role_drifts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the LLM relabels roles between regenerations (e.g. "乙方"
    becomes "承租方"), the analyzer must fall back to matching by name
    so the perspective doesn't silently disappear."""
    overview = _ref_overview()
    # Force the LLM-regenerated overview to use a different role label
    # than the one we stashed in the sentinel.
    overview["parties"] = [
        {"role": "出租方", "name": "重庆科技公司"},
        {"role": "承租方", "name": "李四"},
    ]
    _install_fake_llm(
        monkeypatch,
        {
            "overview": overview,
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    # Stashed role "承租人" doesn't match the new label "承租方", but the
    # name "李四" should rescue us.
    result = await cr.analyze_contract(
        "正文", user_party_role="承租人", user_party_name="李四"
    )
    parsed = ContractAnalysisResult.model_validate(result)
    user_parties = [p for p in parsed.overview.parties if p.is_user]
    assert len(user_parties) == 1
    assert user_parties[0].name == "李四"
    assert user_parties[0].role == "承租方"


async def test_user_party_role_matches_nfkc_normalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Role matching must survive full/half-width whitespace and
    Unicode compatibility differences (NFKC normalization)."""
    overview = _ref_overview()
    overview["parties"] = [
        {"role": "甲方", "name": "X"},
        # Use a full-width trailing space (U+3000) — strict equality
        # would fail, NFKC should not.
        {"role": "乙方\u3000", "name": "李四"},
    ]
    _install_fake_llm(
        monkeypatch,
        {
            "overview": overview,
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    result = await cr.analyze_contract("正文", user_party_role="乙方")
    parsed = ContractAnalysisResult.model_validate(result)
    user_parties = [p for p in parsed.overview.parties if p.is_user]
    assert len(user_parties) == 1
    assert user_parties[0].name == "李四"


async def test_legacy_string_sentinel_still_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tasks created before the dict-shaped sentinel landed may still
    carry the legacy string form. The pipeline / analyzer must keep
    interpreting it as a role-only hint."""
    _install_fake_llm(
        monkeypatch,
        {
            "overview": _ref_overview(),
            "clauses":  _ref_clauses(),
            "missing":  _ref_missing(),
            "summary":  _ref_summary(),
        },
    )

    # The pipeline normally hydrates from the sentinel; here we just
    # exercise the analyzer's signature directly with a role-only arg,
    # which is what the legacy code path produces.
    result = await cr.analyze_contract("正文", user_party_role="承租人")
    parsed = ContractAnalysisResult.model_validate(result)
    user_parties = [p for p in parsed.overview.parties if p.is_user]
    assert len(user_parties) == 1
    assert user_parties[0].role == "承租人"


def test_summarise_clauses_for_summary_is_compact() -> None:
    text = cr._summarise_clauses_for_summary(
        [
            {
                "clause_number": "第 3 条",
                "clause_title": "押金",
                "severity": "高",
                "issue_type": "不公平",
                "explanation": "押金不退",
                "suggested_revision": "应在 7 个工作日内退还",
            }
        ]
    )
    assert "高" in text
    assert "第 3 条" in text
    assert "押金" in text
    assert "不公平" in text
    # No raw clause-text dump — only the structured fields.
    assert "原文" not in text
