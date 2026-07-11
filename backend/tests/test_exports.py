"""Smoke tests for the DOCX / PDF exporters.

These don't try to validate the visual output — they only confirm that
calling the exporter on a realistic ``result_contract`` produces a
well-formed binary that downstream readers can open. That's enough to
catch font / template / encoding regressions before they hit
production.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.exports import build_docx_report, build_pdf_report


# ---------------------------------------------------------------------------
# Fixture data — a tiny but realistic finished review
# ---------------------------------------------------------------------------


def _sample_task() -> SimpleNamespace:
    """Minimal duck-typed Task stand-in (the exporters only read a handful
    of attributes, so we avoid spinning up SQLAlchemy)."""
    return SimpleNamespace(
        id="task1234567890abcdef",
        filename="测试合同 · 北京 XX 公司租赁协议.pdf",
        contract_type="房屋租赁",
        created_at=datetime(2026, 5, 26, 14, 30, tzinfo=timezone.utc),
    )


def _sample_result_contract() -> dict:
    return {
        "overview": {
            "contract_type": "房屋租赁",
            "tldr": "整体偏向出租人，押金条款与提前解约违约金过重。",
            "overall_fairness": "明显偏出租人",
            "contract_value": "月租金 5000 元",
            "contract_period": "2025-01-01 至 2025-12-31",
            "governing_law": "中华人民共和国法律",
            "jurisdiction": "北京市朝阳区人民法院",
            "parties": [
                {"role": "甲方", "name": "王五", "nature": "自然人", "is_user": False},
                {"role": "乙方", "name": "张三", "nature": "自然人", "is_user": True},
            ],
        },
        "clauses": [
            {
                "clause_number": "第 6 条",
                "clause_title": "提前退租",
                "original_text": "乙方提前退租须支付 2 个月租金作为违约金；全部押金不予退还。",
                "issue_type": "过度赔偿",
                "severity": "高",
                "explanation": "若你只是因工作变动需要提前一个月退租，按本条要承担 2 个月租金 + 1 万押金，合计 2 万元，远超出租人实际损失。",
                "suggested_revision": (
                    "乙方提前解除合同的，需提前 30 日书面通知甲方；\n"
                    "甲方可扣留剩余押金 50% 作为违约金，押金其余部分应在乙方迁出后 7 日内退还。"
                ),
                "legal_basis": "《民法典》第 585 条（违约金过分高于实际损失的可请求调整）",
            },
            {
                "clause_number": "第 4 条",
                "clause_title": "押金",
                "original_text": "乙方须在签订本合同之日支付押金 10000 元。",
                "issue_type": "缺失说明",
                "severity": "中",
                "explanation": "原文没有约定押金何时退还、扣减规则。",
                "suggested_revision": "押金应于合同终止之日起 7 个工作日内全额退还。",
                "legal_basis": None,
            },
        ],
        "missing_clauses": [
            {
                "clause_name": "争议解决方式",
                "why_needed": "缺失会让纠纷处理增加难度。",
                "suggested_text": "如双方产生争议，由甲方所在地法院管辖。",
                "severity": "中",
            }
        ],
        "summary": (
            "结论先行：这是一份明显偏向出租人的房屋租赁合同，建议你协商修改后再签。\n\n"
            "核心风险：第 6 条提前退租违约金过高（2 个月租金 + 全部押金）；"
            "第 4 条押金没有约定退还时限，可能造成押金被无限期扣留。\n\n"
            "谈判建议：1) 押金退还时限改为 7 个工作日内；"
            "2) 提前退租违约金降至 1 个月租金内；"
            "3) 补充争议解决条款，建议约定北京仲裁委员会仲裁。\n\n"
            "最终行动建议：让对方修改后再签。"
        ),
        # Server-only sentinel — exporters MUST be tolerant of (or even
        # actively scrub) this; the route layer scrubs it but nothing
        # stops a future caller from passing it through, so verify the
        # exporter doesn't crash.
        "_pending_user_role": {"role": "乙方", "name": "张三"},
    }


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def test_docx_export_produces_valid_zip_with_word_payload() -> None:
    """A .docx is a ZIP archive containing ``word/document.xml``. Open it
    with python-docx (round-trip) to verify the file is well-formed."""
    payload = build_docx_report(_sample_task(), _sample_result_contract())
    assert isinstance(payload, bytes)
    assert payload.startswith(b"PK"), "DOCX must be a ZIP container"
    assert len(payload) > 5000, "DOCX should not be suspiciously small"

    from docx import Document

    doc = Document(io.BytesIO(payload))
    text = "\n".join(p.text for p in doc.paragraphs)
    # A few content anchors that should round-trip exactly.
    assert "测试合同" in text
    assert "房屋租赁" in text
    assert "提前退租" in text
    assert "建议改写" in text or "建议补充" in text
    # The summary should be present.
    assert "明显偏向出租人" in text


def test_docx_export_handles_empty_result_contract() -> None:
    """Edge case: a task whose pipeline crashed before producing a
    contract review still needs to be exportable — we just emit the
    header + footer."""
    payload = build_docx_report(_sample_task(), {})
    assert payload.startswith(b"PK")
    from docx import Document

    doc = Document(io.BytesIO(payload))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "测试合同" in text  # title still rendered
    assert "本报告由 AI 合同审查工具生成" in text  # footer still rendered


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def test_pdf_export_produces_valid_pdf_header() -> None:
    """A PDF must start with ``%PDF-`` magic bytes and end with ``%%EOF``."""
    payload = build_pdf_report(_sample_task(), _sample_result_contract())
    assert isinstance(payload, bytes)
    assert payload.startswith(b"%PDF-"), "PDF magic bytes missing"
    assert b"%%EOF" in payload[-32:], "PDF EOF marker missing"
    assert len(payload) > 5000, "PDF should not be suspiciously small"


def test_pdf_export_round_trips_with_pymupdf() -> None:
    """Use PyMuPDF (already a dep for upload extraction) to actually open
    the generated PDF, count pages, and pull text. Catches font /
    structure regressions that the magic-bytes check can't see."""
    payload = build_pdf_report(_sample_task(), _sample_result_contract())
    import fitz  # PyMuPDF

    doc = fitz.open(stream=payload, filetype="pdf")
    try:
        assert doc.page_count >= 1
        # Concatenate all page text and look for content anchors. Using
        # pymupdf's text extraction (not OCR) means CJK font registration
        # actually has to work — empty text means the CID font wasn't
        # picked up correctly.
        all_text = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()
    assert "房屋租赁" in all_text
    assert "提前退租" in all_text
    assert "本报告由 AI 合同审查工具生成" in all_text


def test_pdf_export_handles_empty_result_contract() -> None:
    payload = build_pdf_report(_sample_task(), {})
    assert payload.startswith(b"%PDF-")
    assert b"%%EOF" in payload[-32:]


# ---------------------------------------------------------------------------
# Edge: weird unicode / xml-special chars in user content shouldn't break
# the PDF's tiny inline-XML parser.
# ---------------------------------------------------------------------------


def test_pdf_export_escapes_xml_special_chars() -> None:
    """User filenames and clause text occasionally contain ``<``, ``>``,
    ``&`` literals. ReportLab's Paragraph parses inline XML, so any
    unescaped angle bracket would crash the build. The exporter has to
    escape them; verify by including some in every text-bearing field."""
    task = _sample_task()
    task.filename = "<特殊> & 合同 v2.pdf"
    rc = _sample_result_contract()
    rc["clauses"][0]["explanation"] = "若 & < > 出现在解释里也不能炸 < script>。"
    rc["summary"] = "<结论> 合同 & 风险都正常。"
    payload = build_pdf_report(task, rc)
    assert payload.startswith(b"%PDF-")
    assert b"%%EOF" in payload[-32:]


@pytest.mark.parametrize("ext", ["docx", "pdf"])
def test_export_does_not_leak_pending_user_role_sentinel(ext: str) -> None:
    """Even if (against the API contract) the caller forgets to scrub
    ``_pending_user_role`` from the dict, the exporter must not include
    it in the rendered output. We verify by checking the rendered text
    doesn't mention the sentinel key."""
    rc = _sample_result_contract()
    assert "_pending_user_role" in rc  # sanity
    if ext == "docx":
        payload = build_docx_report(_sample_task(), rc)
        from docx import Document

        doc = Document(io.BytesIO(payload))
        text = "\n".join(p.text for p in doc.paragraphs)
    else:
        payload = build_pdf_report(_sample_task(), rc)
        import fitz

        doc = fitz.open(stream=payload, filetype="pdf")
        try:
            text = "\n".join(page.get_text() for page in doc)
        finally:
            doc.close()
    assert "_pending_user_role" not in text
