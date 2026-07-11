"""PDF export for a finished contract review task.

Mirrors :mod:`docx_export` but produces a read-only A4 PDF using
ReportLab's Platypus layout. ReportLab ships built-in CID fonts
(``STSong-Light`` etc.) that handle simplified Chinese without any
external TTF dependency, which is the only reason we're not on
WeasyPrint / xhtml2pdf — those need Pango / Cairo on Linux which bloat
the Docker image considerably.
"""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
)


# ---------------------------------------------------------------------------
# Font registration (one-shot, idempotent)
# ---------------------------------------------------------------------------

# CID fonts ship with reportlab; ``STSong-Light`` is the simplified-Chinese
# default and renders body text well. We register it on import and reuse
# the same name in every paragraph style.
_CJK_FONT = "STSong-Light"
_CJK_FONT_BOLD = "STSong-Light"  # CID fonts are single-weight; we fake bold via colour
_FONT_REGISTERED = False


def _ensure_fonts() -> None:
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(_CJK_FONT))
    except Exception:  # noqa: BLE001
        # If the CID font is missing for any reason, fall back to Helvetica
        # which won't render CJK correctly but at least won't crash.
        pass
    _FONT_REGISTERED = True


# ---------------------------------------------------------------------------
# Severity → colour. Same palette as the on-screen badges + DOCX export
# so reports look visually consistent across formats.
# ---------------------------------------------------------------------------

_SEVERITY_HEX: Dict[str, str] = {
    "高": "#C0293D",
    "中": "#C26A05",
    "低": "#036FA0",
    "无": "#575968",
}


# ---------------------------------------------------------------------------
# Style sheet
# ---------------------------------------------------------------------------


def _build_styles() -> Dict[str, ParagraphStyle]:
    """Build the small set of named ParagraphStyles we use throughout.

    Every style explicitly sets ``fontName`` (the registered CJK CID
    font) so we don't have to remember to merge a "common" mapping —
    that previously caused duplicate-kwarg crashes when an explicit
    style override collided with a spread default.
    """
    base = getSampleStyleSheet()["Normal"]
    return {
        "Title": ParagraphStyle(
            name="Title",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=18,
            leading=24,
            spaceAfter=4,
            textColor=colors.HexColor("#0F172A"),
        ),
        "Meta": ParagraphStyle(
            name="Meta",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=9,
            leading=12,
            spaceAfter=10,
            textColor=colors.HexColor("#64748B"),
        ),
        "H2": ParagraphStyle(
            name="H2",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=14,
            leading=20,
            spaceBefore=14,
            spaceAfter=6,
            textColor=colors.HexColor("#0F172A"),
        ),
        "H3": ParagraphStyle(
            name="H3",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=12,
            leading=18,
            spaceBefore=10,
            spaceAfter=3,
            textColor=colors.HexColor("#0F172A"),
        ),
        "Body": ParagraphStyle(
            name="Body",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=10.5,
            leading=15,
            spaceAfter=4,
            alignment=TA_JUSTIFY,
            textColor=colors.HexColor("#1F2937"),
        ),
        "Quote": ParagraphStyle(
            name="Quote",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=10,
            leading=14,
            leftIndent=14,
            rightIndent=4,
            spaceAfter=4,
            textColor=colors.HexColor("#475569"),
            borderColor=colors.HexColor("#CBD5E1"),
            borderWidth=0,
            borderPadding=2,
        ),
        "Code": ParagraphStyle(
            name="Code",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=10,
            leading=14,
            leftIndent=14,
            rightIndent=14,
            spaceBefore=2,
            spaceAfter=8,
            textColor=colors.HexColor("#15803D"),
            backColor=colors.HexColor("#ECFDF5"),
            borderColor=colors.HexColor("#A7F3D0"),
            borderWidth=0.5,
            borderPadding=6,
        ),
        "Footer": ParagraphStyle(
            name="Footer",
            parent=base,
            fontName=_CJK_FONT,
            fontSize=8,
            leading=10,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#94A3B8"),
        ),
    }


# ---------------------------------------------------------------------------
# Inline-XML escaping helpers
# ---------------------------------------------------------------------------


def _xml_escape(s: str) -> str:
    """Reportlab's Paragraph parses a small XML subset, so any literal
    ``<`` / ``>`` / ``&`` in user content has to be escaped."""
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _newlines_to_br(s: str) -> str:
    """Preserve hard newlines in original-text / suggested-revision blocks
    by converting them to ``<br/>`` tags Paragraph understands."""
    return _xml_escape(s).replace("\n", "<br/>")


def _bold(s: str) -> str:
    """Bold a snippet — colour-shifted to visually weigh more even though
    the CID font is single-weight."""
    return f'<font color="#0F172A"><b>{_xml_escape(s)}</b></font>'


def _severity_chip(severity: str) -> str:
    """A `[高风险]`-style coloured tag rendered inline in a heading."""
    if not severity or severity == "无":
        return ""
    colour = _SEVERITY_HEX.get(severity, _SEVERITY_HEX["无"])
    return (
        f'  <font color="{colour}" size="9"><b>'
        f"[{_xml_escape(severity)}风险]</b></font>"
    )


# ---------------------------------------------------------------------------
# Section builders — each returns a list of flowables
# ---------------------------------------------------------------------------


def _build_header(task: Any, styles: Dict[str, ParagraphStyle]) -> List[Any]:
    flow: List[Any] = []
    flow.append(Paragraph(_xml_escape(task.filename or "合同审查报告"), styles["Title"]))
    meta_parts: List[str] = []
    if getattr(task, "id", None):
        meta_parts.append(f"任务 {task.id[:12]}")
    if getattr(task, "contract_type", None):
        meta_parts.append(_xml_escape(str(task.contract_type)))
    created = getattr(task, "created_at", None)
    if isinstance(created, datetime):
        meta_parts.append(f"分析时间 {created:%Y-%m-%d %H:%M}")
    elif created:
        meta_parts.append(f"分析时间 {_xml_escape(str(created))}")
    if meta_parts:
        flow.append(Paragraph(" · ".join(meta_parts), styles["Meta"]))
    flow.append(HRFlowable(width="100%", thickness=0.4, color=colors.HexColor("#E2E8F0")))
    flow.append(Spacer(1, 6))
    return flow


def _build_overview(
    overview: Dict[str, Any], styles: Dict[str, ParagraphStyle]
) -> List[Any]:
    if not overview:
        return []
    flow: List[Any] = [Paragraph("合同概览", styles["H2"])]

    if overview.get("tldr"):
        flow.append(Paragraph(_xml_escape(str(overview["tldr"])), styles["Quote"]))

    def kv(label: str, value: str) -> None:
        if not value:
            return
        flow.append(
            Paragraph(f"{_bold(label)}：{_xml_escape(value)}", styles["Body"])
        )

    kv("类型", str(overview.get("contract_type") or ""))
    kv("标的", str(overview.get("contract_value") or ""))
    kv("期限", str(overview.get("contract_period") or ""))
    kv("适用法律", str(overview.get("governing_law") or ""))
    kv("管辖", str(overview.get("jurisdiction") or ""))
    kv("签订日期", str(overview.get("signing_date") or ""))
    kv("生效日期", str(overview.get("effective_date") or ""))
    kv("总体公平度", str(overview.get("overall_fairness") or ""))

    parties = overview.get("parties") or []
    if parties:
        flow.append(Paragraph(_bold("当事人"), styles["Body"]))
        for p in parties:
            if not isinstance(p, dict):
                continue
            label_parts = [p.get("role"), p.get("name"), p.get("nature")]
            label = " · ".join(filter(None, [str(x or "").strip() for x in label_parts]))
            if p.get("is_user"):
                label += "（我）"
            flow.append(
                Paragraph(f"• {_xml_escape(label)}", styles["Body"])
            )
    return flow


def _build_clauses(
    clauses: List[Dict[str, Any]], styles: Dict[str, ParagraphStyle]
) -> List[Any]:
    if not clauses:
        return []
    flow: List[Any] = [Paragraph(f"逐条分析（{len(clauses)} 条）", styles["H2"])]
    for c in clauses:
        if not isinstance(c, dict):
            continue
        # Build each clause as a KeepTogether block so a single finding
        # never breaks awkwardly across pages mid-paragraph.
        block: List[Any] = []
        head_parts = [str(c.get("clause_number") or ""), str(c.get("clause_title") or "")]
        head = " · ".join(filter(None, head_parts)) or "条款"
        head_html = _xml_escape(head) + _severity_chip(str(c.get("severity") or ""))
        block.append(Paragraph(head_html, styles["H3"]))

        if c.get("issue_type") and c["issue_type"] != "无问题":
            block.append(
                Paragraph(
                    f"{_bold('类型')}：{_xml_escape(str(c['issue_type']))}",
                    styles["Body"],
                )
            )
        if c.get("original_text"):
            block.append(Paragraph(_newlines_to_br(str(c["original_text"])), styles["Quote"]))
        if c.get("explanation"):
            block.append(Paragraph(_newlines_to_br(str(c["explanation"])), styles["Body"]))
        if c.get("suggested_revision"):
            block.append(Paragraph(_bold("建议改写"), styles["Body"]))
            block.append(
                Paragraph(_newlines_to_br(str(c["suggested_revision"])), styles["Code"])
            )
        if c.get("legal_basis"):
            block.append(
                Paragraph(
                    f"{_bold('法律依据')}：{_xml_escape(str(c['legal_basis']))}",
                    styles["Body"],
                )
            )
        flow.append(KeepTogether(block))
    return flow


def _build_missing(
    missing: List[Dict[str, Any]], styles: Dict[str, ParagraphStyle]
) -> List[Any]:
    if not missing:
        return []
    flow: List[Any] = [Paragraph(f"缺失条款（{len(missing)} 条）", styles["H2"])]
    for m in missing:
        if not isinstance(m, dict):
            continue
        block: List[Any] = []
        head_html = (
            _xml_escape(str(m.get("clause_name") or "（未命名）"))
            + _severity_chip(str(m.get("severity") or ""))
        )
        block.append(Paragraph(head_html, styles["H3"]))
        if m.get("why_needed"):
            block.append(Paragraph(_newlines_to_br(str(m["why_needed"])), styles["Body"]))
        if m.get("suggested_text"):
            block.append(Paragraph(_bold("建议补充"), styles["Body"]))
            block.append(
                Paragraph(_newlines_to_br(str(m["suggested_text"])), styles["Code"])
            )
        flow.append(KeepTogether(block))
    return flow


def _build_summary(summary: str, styles: Dict[str, ParagraphStyle]) -> List[Any]:
    if not summary or not summary.strip():
        return []
    flow: List[Any] = [Paragraph("综合建议", styles["H2"])]
    for chunk in summary.strip().split("\n\n"):
        chunk = chunk.strip()
        if chunk:
            flow.append(Paragraph(_newlines_to_br(chunk), styles["Body"]))
    return flow


# ---------------------------------------------------------------------------
# Page footer (disclaimer + page numbers)
# ---------------------------------------------------------------------------


_DISCLAIMER = (
    "本报告由 AI 合同审查工具生成，仅供参考，不构成正式法律意见。"
    "重大合同请咨询执业律师。"
)


def _on_page(canvas, doc):
    """Draw the disclaimer + page number band at the bottom of every page."""
    canvas.saveState()
    canvas.setFont(_CJK_FONT, 8)
    canvas.setFillColor(colors.HexColor("#94A3B8"))
    text = f"{_DISCLAIMER}　·　第 {doc.page} 页"
    canvas.drawCentredString(A4[0] / 2, 12 * mm, text)
    canvas.restoreState()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_pdf_report(task: Any, result_contract: Dict[str, Any]) -> bytes:
    """Build a PDF report and return the binary payload.

    See :func:`docx_export.build_docx_report` for the calling contract —
    same task / public-result-contract pair as the DOCX exporter.
    """
    _ensure_fonts()
    styles = _build_styles()

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title=task.filename or "合同审查报告",
        author="contract-analyzer",
    )
    frame = Frame(
        doc.leftMargin,
        doc.bottomMargin,
        doc.width,
        doc.height,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="main",
    )
    doc.addPageTemplates([PageTemplate(id="default", frames=[frame], onPage=_on_page)])

    flow: List[Any] = []
    flow.extend(_build_header(task, styles))
    overview = result_contract.get("overview") or {}
    if isinstance(overview, dict):
        flow.extend(_build_overview(overview, styles))
    clauses = result_contract.get("clauses") or []
    if isinstance(clauses, list):
        flow.extend(_build_clauses(clauses, styles))
    missing = result_contract.get("missing_clauses") or []
    if isinstance(missing, list):
        flow.extend(_build_missing(missing, styles))
    summary = result_contract.get("summary") or ""
    if isinstance(summary, str):
        flow.extend(_build_summary(summary, styles))

    doc.build(flow)
    return buf.getvalue()
