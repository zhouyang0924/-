"""DOCX export for a finished contract review task.

Builds an editable Word document with the same logical structure as the
on-screen result page:

1. Title + meta strip (filename / task id / contract type / created)
2. Overview card (contract type, parties, period, value, fairness, tldr)
3. Clause-by-clause findings (with severity tag + suggested revision in a
   shaded code-style box)
4. Missing-clause list (same shape as clauses minus original-text)
5. Summary letter (the LLM-written advisory letter)
6. Footer disclaimer

The output is a ``bytes`` payload so router code can stream it back
without touching a temp file. Designed to render reasonably on Microsoft
Word, WPS, LibreOffice, and Pages — we stay on built-in styles wherever
possible and only override font / colour where needed.
"""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor


# ---------------------------------------------------------------------------
# Styling constants
# ---------------------------------------------------------------------------

# Severity → RGB. Mirrors the Tailwind palette used in the frontend so the
# Word report visually matches what users saw in the browser.
_SEVERITY_COLOURS: Dict[str, RGBColor] = {
    "高": RGBColor(0xC0, 0x29, 0x3D),  # rose-700-ish
    "中": RGBColor(0xC2, 0x6A, 0x05),  # amber-700-ish
    "低": RGBColor(0x03, 0x6F, 0xA0),  # sky-700-ish
    "无": RGBColor(0x57, 0x59, 0x68),  # slate-600
}

# Default body font. Word uses "Calibri" by default, which on most Windows
# installs falls back to MS YaHei for Chinese glyphs — works but renders
# slightly cramped. Forcing 宋体 / 微软雅黑 explicitly gives a cleaner look
# and matches what Chinese law firms typically expect in formal documents.
_BODY_FONT_LATIN = "Calibri"
_BODY_FONT_CJK = "Microsoft YaHei"


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


def _set_cjk_font(run, font_name: str = _BODY_FONT_CJK) -> None:
    """Force the East-Asian font on a run.

    python-docx exposes ``run.font.name`` for the Latin font family but
    Word stores the CJK font in a separate attribute (`<w:eastAsia>`).
    Without this override Word would render Chinese in whatever the
    default theme picked, which is often a mismatch with the Latin font
    we set above.
    """
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        from docx.oxml import OxmlElement

        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), font_name)
    rFonts.set(qn("w:hAnsi"), _BODY_FONT_LATIN)
    rFonts.set(qn("w:ascii"), _BODY_FONT_LATIN)


def _add_para(
    doc: Document,
    text: str,
    *,
    style: str | None = None,
    bold: bool = False,
    italic: bool = False,
    size_pt: float | None = None,
    colour: RGBColor | None = None,
    align: int | None = None,
):
    """Append a paragraph with consistent CJK font handling."""
    p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    if align is not None:
        p.alignment = align
    if not text:
        return p
    run = p.add_run(text)
    run.bold = bold
    run.italic = italic
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if colour is not None:
        run.font.color.rgb = colour
    _set_cjk_font(run)
    return p


def _add_meta_line(doc: Document, parts: List[str]) -> None:
    """One small grey line of dot-separated metadata under the title."""
    if not parts:
        return
    p = doc.add_paragraph()
    run = p.add_run(" · ".join(parts))
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x77, 0x77, 0x88)
    _set_cjk_font(run)


def _add_kv_line(doc: Document, label: str, value: str) -> None:
    """``**label**: value`` style — bold key, regular value."""
    if not value:
        return
    p = doc.add_paragraph()
    k = p.add_run(f"{label}: ")
    k.bold = True
    _set_cjk_font(k)
    v = p.add_run(value)
    _set_cjk_font(v)


def _add_quote_box(doc: Document, text: str) -> None:
    """Indented italic quote-style paragraph for original-text snippets."""
    if not text:
        return
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Pt(18)
    run = p.add_run(text)
    run.italic = True
    run.font.size = Pt(10.5)
    run.font.color.rgb = RGBColor(0x5A, 0x5A, 0x6E)
    _set_cjk_font(run)


def _add_code_box(doc: Document, text: str) -> None:
    """Mono-ish indented box for suggested-revision text. Word doesn't
    have a true code-block style, so we approximate with indent + smaller
    monospace-ish font + a subtle teal colour."""
    if not text:
        return
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Pt(18)
    p.paragraph_format.right_indent = Pt(18)
    run = p.add_run(text)
    run.font.size = Pt(10.5)
    run.font.color.rgb = RGBColor(0x16, 0x6F, 0x4E)  # emerald-700-ish
    run.font.name = "Consolas"
    _set_cjk_font(run, font_name="Microsoft YaHei")


def _add_severity_tag(p, severity: str) -> None:
    """Append a "[高风险]" / "[中]" tag run to an existing paragraph."""
    if not severity or severity == "无":
        return
    run = p.add_run(f"  [{severity}风险]")
    run.bold = True
    run.font.size = Pt(10)
    run.font.color.rgb = _SEVERITY_COLOURS.get(severity, _SEVERITY_COLOURS["无"])
    _set_cjk_font(run)


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _section_title(doc: Document, name: str, count: int | None = None) -> None:
    """Heading 2 + optional " (N 条)" suffix."""
    text = name if count is None else f"{name}（{count} 条）"
    p = doc.add_heading(level=2)
    run = p.add_run(text)
    _set_cjk_font(run)


def _build_header(doc: Document, task: Any) -> None:
    """Title + meta strip."""
    title = doc.add_heading(level=0)
    run = title.add_run(task.filename or "合同审查报告")
    _set_cjk_font(run)

    meta: List[str] = []
    if getattr(task, "id", None):
        meta.append(f"任务 {task.id[:12]}")
    if getattr(task, "contract_type", None):
        meta.append(str(task.contract_type))
    if getattr(task, "created_at", None):
        try:
            meta.append(
                f"分析时间 {task.created_at:%Y-%m-%d %H:%M}"
                if isinstance(task.created_at, datetime)
                else f"分析时间 {task.created_at}"
            )
        except Exception:  # noqa: BLE001
            pass
    _add_meta_line(doc, meta)


def _build_overview(doc: Document, overview: Dict[str, Any]) -> None:
    if not overview:
        return
    _section_title(doc, "合同概览")

    if overview.get("tldr"):
        _add_quote_box(doc, str(overview["tldr"]))

    _add_kv_line(doc, "类型", str(overview.get("contract_type") or ""))
    _add_kv_line(doc, "标的", str(overview.get("contract_value") or ""))
    _add_kv_line(doc, "期限", str(overview.get("contract_period") or ""))
    _add_kv_line(doc, "适用法律", str(overview.get("governing_law") or ""))
    _add_kv_line(doc, "管辖", str(overview.get("jurisdiction") or ""))
    _add_kv_line(doc, "签订日期", str(overview.get("signing_date") or ""))
    _add_kv_line(doc, "生效日期", str(overview.get("effective_date") or ""))
    _add_kv_line(doc, "总体公平度", str(overview.get("overall_fairness") or ""))

    parties = overview.get("parties") or []
    if parties:
        _add_para(doc, "当事人", bold=True)
        for p in parties:
            if not isinstance(p, dict):
                continue
            label_parts = [p.get("role"), p.get("name"), p.get("nature")]
            label = " · ".join(filter(None, [str(x or "").strip() for x in label_parts]))
            if p.get("is_user"):
                label += "（我）"
            para = doc.add_paragraph(style="List Bullet")
            run = para.add_run(label)
            _set_cjk_font(run)


def _build_clauses(doc: Document, clauses: List[Dict[str, Any]]) -> None:
    if not clauses:
        return
    _section_title(doc, "逐条分析", count=len(clauses))
    for c in clauses:
        if not isinstance(c, dict):
            continue
        head_parts = [str(c.get("clause_number") or ""), str(c.get("clause_title") or "")]
        head = " · ".join(filter(None, head_parts)) or "条款"
        h = doc.add_heading(level=3)
        run = h.add_run(head)
        _set_cjk_font(run)
        _add_severity_tag(h, str(c.get("severity") or ""))

        if c.get("issue_type") and c["issue_type"] != "无问题":
            _add_kv_line(doc, "类型", str(c["issue_type"]))
        if c.get("original_text"):
            _add_quote_box(doc, str(c["original_text"]))
        if c.get("explanation"):
            _add_para(doc, str(c["explanation"]))
        if c.get("suggested_revision"):
            _add_para(doc, "建议改写：", bold=True, size_pt=10.5)
            _add_code_box(doc, str(c["suggested_revision"]))
        if c.get("legal_basis"):
            _add_kv_line(doc, "法律依据", str(c["legal_basis"]))


def _build_missing(doc: Document, missing: List[Dict[str, Any]]) -> None:
    if not missing:
        return
    _section_title(doc, "缺失条款", count=len(missing))
    for m in missing:
        if not isinstance(m, dict):
            continue
        h = doc.add_heading(level=3)
        run = h.add_run(str(m.get("clause_name") or "（未命名）"))
        _set_cjk_font(run)
        _add_severity_tag(h, str(m.get("severity") or ""))
        if m.get("why_needed"):
            _add_para(doc, str(m["why_needed"]))
        if m.get("suggested_text"):
            _add_para(doc, "建议补充：", bold=True, size_pt=10.5)
            _add_code_box(doc, str(m["suggested_text"]))


def _build_summary(doc: Document, summary: str) -> None:
    if not summary or not summary.strip():
        return
    _section_title(doc, "综合建议")
    # The summary is one long letter; split on blank lines so Word
    # renders it as proper paragraphs instead of one giant block.
    for chunk in summary.strip().split("\n\n"):
        if chunk.strip():
            _add_para(doc, chunk.strip())


def _build_footer(doc: Document) -> None:
    """Disclaimer + generator credit."""
    doc.add_paragraph()  # spacer
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(
        "本报告由 AI 合同审查工具生成，仅供参考，不构成正式法律意见。"
        "重大合同请咨询执业律师。"
    )
    run.font.size = Pt(9)
    run.italic = True
    run.font.color.rgb = RGBColor(0x88, 0x88, 0x99)
    _set_cjk_font(run)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_docx_report(task: Any, result_contract: Dict[str, Any]) -> bytes:
    """Build a Word report and return the binary payload.

    Parameters
    ----------
    task:
        The SQLAlchemy ``Task`` row (anything with ``filename``, ``id``,
        ``contract_type``, ``created_at`` works — duck-typed so tests can
        pass a stub).
    result_contract:
        The **public** ``result_contract`` dict (already scrubbed of any
        ``_pending_user_role`` sentinel etc. — caller's responsibility,
        same as for share / TaskDetail responses).
    """
    doc = Document()

    # Tweak the default Normal style font once so paragraphs we *don't*
    # explicitly style still pick up Calibri + 微软雅黑 instead of the
    # template default (which is sometimes Cambria).
    normal = doc.styles["Normal"]
    normal.font.name = _BODY_FONT_LATIN
    normal.font.size = Pt(11)

    _build_header(doc, task)
    overview = result_contract.get("overview") or {}
    if isinstance(overview, dict):
        _build_overview(doc, overview)
    clauses = result_contract.get("clauses") or []
    if isinstance(clauses, list):
        _build_clauses(doc, clauses)
    missing = result_contract.get("missing_clauses") or []
    if isinstance(missing, list):
        _build_missing(doc, missing)
    summary = result_contract.get("summary") or ""
    if isinstance(summary, str):
        _build_summary(doc, summary)
    _build_footer(doc)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
