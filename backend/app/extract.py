"""Robust text extraction for PDFs / DOCX / images / plain text.

Pipeline highlights:
- File-type is sniffed from magic bytes first, then validated against extension.
- PDFs use PyMuPDF as primary engine (clean Unicode, fast). Falls back to
  pdfplumber if PyMuPDF returns suspiciously little text.
- If both engines yield very little text (likely a scanned PDF), the pages are
  rendered to images and OCR'd via Tesseract — but only if Tesseract is
  available; otherwise we return whatever text we got.
- Output text is post-processed to repair common artefacts:
    * de-hyphenate words split across line breaks (e.g. "re-\nsearch" -> "research")
    * normalise Unicode ligatures (ﬁ ﬂ ﬃ ...) and common smart quotes / dashes
    * strip mojibake produced by historical cp936 round-trips
    * collapse repeated whitespace and obvious running headers
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Tuple

logger = logging.getLogger(__name__)

SUPPORTED_EXT = {
    ".pdf",
    ".docx",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tiff",
    ".txt",
    ".md",
}

# Heuristic: minimum useful chars per PDF page. If average drops below this
# we consider the PDF likely image-only and trigger OCR fallback.
PDF_OCR_TRIGGER_CHARS_PER_PAGE = 80


def is_supported(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_EXT


# ---------------------------------------------------------------------------
# Type detection
# ---------------------------------------------------------------------------


def detect_file_type_by_magic(data: bytes) -> str:
    """Return one of: pdf | docx | image | text | unknown based on magic bytes."""
    if not data:
        return "unknown"
    if data.startswith(b"%PDF"):
        return "pdf"
    # ZIP container — could be docx, xlsx, pptx; we only treat docx here.
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        return "docx"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if data.startswith(b"\xff\xd8\xff"):  # JPEG
        return "image"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    if data.startswith(b"BM"):  # BMP
        return "image"
    if data[:4] in (b"II*\x00", b"MM\x00*"):  # TIFF
        return "image"
    # Decode-attempt fallback for text
    try:
        data[:4096].decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        try:
            data[:4096].decode("gb18030")
            return "text"
        except UnicodeDecodeError:
            return "unknown"


def detect_file_type(filename: str, data: bytes | None = None) -> str:
    """Prefer magic bytes; fall back to extension when bytes unavailable."""
    if data is not None:
        magic = detect_file_type_by_magic(data)
        if magic != "unknown":
            return magic
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}:
        return "image"
    if ext in {".txt", ".md"}:
        return "text"
    return "unknown"


# ---------------------------------------------------------------------------
# Text post-processing
# ---------------------------------------------------------------------------


_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}

# Quotes / dashes get normalised because they confuse downstream JSON output
# of DeepSeek; bullets are *kept* (they convey list structure to the LLM).
_DASH_QUOTE_NORMALISE = {
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "–": "-",
    "—": "-",
}


_MOJIBAKE_MARKERS = ("鈥", "鈭", "盲", "锛", "鈫", "鈩", "鈦", "肯", "屄", "撓")


def _try_repair_cp936_mojibake(text: str) -> str:
    """Repair UTF-8 byte sequences that were once round-tripped through cp936.

    Operates on *short runs* (suspect char + a few latin neighbours) instead
    of the whole document, so a paper that has both a stray "V盲lisuo" *and*
    legitimate non-cp936 content (math symbols, etc.) still gets the local
    repair without the safety check rejecting the whole document.
    """
    if not any(m in text for m in _MOJIBAKE_MARKERS):
        return text

    pattern = re.compile(
        r"[A-Za-z0-9.,'\"\-\(\)\s]{0,4}"
        r"[鈥鈭盲锛鈫鈩鈦肯屄撓]+"
        r"[A-Za-z0-9.,'\"\-\(\)\s]{0,4}"
    )

    def repair_run(match: re.Match) -> str:
        run = match.group(0)
        try:
            fixed = run.encode("cp936", errors="ignore").decode("utf-8", errors="ignore")
        except (UnicodeDecodeError, UnicodeEncodeError):
            return run
        before = sum(run.count(m) for m in _MOJIBAKE_MARKERS)
        after = sum(fixed.count(m) for m in _MOJIBAKE_MARKERS)
        if after < before and fixed:
            return fixed
        return run

    return pattern.sub(repair_run, text)


def _dehyphenate(text: str) -> str:
    # Word-broken hyphenation across newline: "re-\nsearch" -> "research"
    # Only join if the hyphen is between two letters and the next line starts lowercase.
    return re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)


# ---------------------------------------------------------------------------
# Soft / hard line-break disambiguation
# ---------------------------------------------------------------------------
#
# PyMuPDF's "text" mode returns one *visual* line per ``\n``; a logical paragraph
# in an academic PDF wraps every ~12 words, so we'd see 10+ ``\n`` per real
# paragraph and no double-newlines at all. We need to tell the two apart so
# downstream segmentation by ``\n\s*\n`` actually gets *paragraphs*.


def _is_paragraph_break(prev: str, curr: str) -> bool:
    """Heuristic: is the boundary between ``prev`` and ``curr`` lines a real
    paragraph break (return True) or just an in-paragraph soft wrap (False)?
    """
    p = prev.rstrip()
    c = curr.lstrip()
    if not p or not c:
        return True  # blank line is always a hard break
    # Hyphenation: "re-" + "search" => keep as soft wrap (dehyphenate runs later)
    if p.endswith("-") and c[:1].isalpha() and c[:1].islower():
        return False
    last = p[-1]
    first = c[:1]
    # Mid-sentence punctuation is *never* a paragraph break
    if last in ",;:":
        return False
    # Terminator (. ! ?): paragraph break *unless* next starts with lowercase
    # (e.g. "... Fig.\n2 shows" — "." was an abbreviation, not a sentence end)
    if last in ".!?":
        if first.isalpha() and first.islower():
            return False
        return True
    # No terminator at the end: probably a soft wrap inside the same paragraph.
    return False


def _merge_soft_breaks(block_text: str) -> str:
    """Within one text block, merge soft line wraps into single spaces while
    preserving explicit paragraph breaks. Returns text with paragraphs
    separated by ``\n\n``.
    """
    if not block_text or "\n" not in block_text:
        return (block_text or "").strip()
    lines = block_text.split("\n")
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            joined = " ".join(s.strip() for s in buf if s.strip()).strip()
            if joined:
                out.append(joined)
            buf.clear()

    for ln in lines:
        s = ln.strip()
        if not s:
            flush()
            continue
        if not buf:
            buf.append(s)
            continue
        prev = buf[-1]
        if _is_paragraph_break(prev, s):
            flush()
            buf.append(s)
        else:
            # Soft wrap. Handle line-broken hyphenation inline so we don't
            # leak "re- search" with the joining space.
            if prev.endswith("-") and s[:1].isalpha() and s[:1].islower():
                buf[-1] = prev[:-1] + s
            else:
                buf.append(s)
    flush()
    return "\n\n".join(out)


def _collapse_whitespace(text: str) -> str:
    # Trim trailing spaces on each line
    text = re.sub(r"[ \t]+(\n)", r"\1", text)
    # Collapse 3+ blank lines into a single blank line
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Single trailing newline
    return text.strip("\n") + "\n"


_PAGE_NUMBER_RE = re.compile(r"^\s*(?:page\s*)?\d{1,4}\s*(?:/\s*\d{1,4}\s*)?$", re.IGNORECASE)
_AUTHOR_HEADER_RE = re.compile(
    r"^[A-Z]\.\s?[A-Za-z\u00c0-\u017f\-']+"          # initial + surname
    r"(?:,\s+[A-Z]\.\s?[A-Za-z\u00c0-\u017f\-']+)*"  # more co-authors
    r"(?:\s+et\s+al\.?)?\s*$"                          # optional "et al."
)
_JOURNAL_REF_RE = re.compile(
    r"^[A-Z][A-Za-z .&]{2,60}\s+\d{1,4}\s*\(\d{4}\)\s*\d{1,8}\s*$"
)


_HEADER_PATTERNS = (
    _PAGE_NUMBER_RE.match,
    _JOURNAL_REF_RE.match,
    _AUTHOR_HEADER_RE.match,
    lambda s: s.lower().startswith(("doi:", "https://doi.org", "http://", "https://")),
    lambda s: bool(re.match(r"^[A-Z][A-Za-z .]{2,40}\s+\d{1,3}$", s)),  # journal + page
)


def _line_is_header_like(s: str) -> bool:
    """Return True if the (possibly multi-segment) line is composed *only* of
    header / footer fragments. PyMuPDF with sort=True can fuse a left-edge
    running header and a right-edge running cite into a single line separated
    by long whitespace runs — we split on >=4 spaces and check each segment.
    """
    s = s.strip()
    if not s:
        return False
    segments = [seg.strip() for seg in re.split(r"\s{4,}", s) if seg.strip()]
    if not segments:
        return False
    return all(any(check(seg) for check in _HEADER_PATTERNS) for seg in segments)


def _strip_running_headers(text: str) -> str:
    """Remove repeating running headers / page numbers / journal cites.

    A line is dropped when it (a) repeats >=5 times *and* (b) every
    whitespace-separated segment of it matches a recognised header pattern
    (bare page number, DOI / URL, journal-ref, "A. Smith, B. Lee et al.").
    Body paragraphs are always preserved.
    """
    lines = text.split("\n")
    if len(lines) < 60:
        return text

    counts: dict[str, int] = {}
    for ln in lines:
        s = ln.strip()
        if 1 <= len(s) <= 240:  # allow fused two-column headers
            counts[s] = counts.get(s, 0) + 1

    threshold = 5
    drop: set[str] = set()
    for s, c in counts.items():
        if c < threshold:
            continue
        if _line_is_header_like(s):
            drop.add(s)

    if not drop:
        return text
    return "\n".join(ln for ln in lines if ln.strip() not in drop)


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = _try_repair_cp936_mojibake(text)
    for src, dst in _LIGATURES.items():
        text = text.replace(src, dst)
    for src, dst in _DASH_QUOTE_NORMALISE.items():
        text = text.replace(src, dst)
    text = _dehyphenate(text)
    text = _strip_running_headers(text)
    text = _collapse_whitespace(text)
    return text


# ---------------------------------------------------------------------------
# PDF extraction
# ---------------------------------------------------------------------------


def _extract_pdf_pymupdf_blocks(data: bytes) -> tuple[str, int]:
    """Primary PDF extractor — uses PyMuPDF's *blocks* mode.

    Each block roughly corresponds to one logical chunk (paragraph, caption,
    section heading, table cell). We then collapse soft line wraps *inside*
    each block via :func:`_merge_soft_breaks`, so the document we hand off
    downstream is split at the *paragraph* level rather than the visual-line
    level. This is the foundation for stable paragraph alignment.
    """
    import pymupdf

    parts: list[str] = []
    page_count = 0
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        page_count = doc.page_count
        for page in doc:
            # sort=True orders blocks top-to-bottom / left-to-right which
            # is much better for multi-column academic PDFs.
            blocks = page.get_text("blocks", sort=True) or []
            for blk in blocks:
                # Tuple shape: (x0, y0, x1, y1, text, block_no, block_type).
                # block_type 0 = text, 1 = image; we only want text.
                if len(blk) < 7:
                    continue
                btype = blk[6]
                if btype != 0:
                    continue
                btext = blk[4] or ""
                merged = _merge_soft_breaks(btext)
                if merged.strip():
                    parts.append(merged.strip())
    return "\n\n".join(parts), page_count


def _extract_pdf_pymupdf(data: bytes) -> tuple[str, int]:
    """Legacy PyMuPDF extractor in *text* mode.

    Kept as a fallback for the very rare case where ``blocks`` mode comes
    back too thin (e.g. born-digital PDFs that store text without any block
    structure). We pass the result through :func:`_merge_soft_breaks` so
    soft line wraps still get collapsed.
    """
    import pymupdf

    parts: list[str] = []
    page_count = 0
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        page_count = doc.page_count
        for page in doc:
            t = page.get_text("text", sort=True) or ""
            if t.strip():
                # text mode emits the whole page as one ``\n``-separated blob;
                # treat the whole page as one block when collapsing wraps.
                parts.append(_merge_soft_breaks(t).strip())
    return "\n\n".join(parts), page_count


def _extract_pdf_pdfplumber(data: bytes) -> tuple[str, int]:
    import pdfplumber

    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        page_count = len(pdf.pages)
        for page in pdf.pages:
            t = page.extract_text() or ""
            if t.strip():
                parts.append(t.strip())
    return "\n\n".join(parts), page_count


def _ocr_pdf_pages(data: bytes) -> str:
    """Render each page to PNG and OCR with Tesseract. Best-effort, skips on error."""
    if not shutil.which("tesseract"):
        logger.info("OCR fallback skipped: tesseract not on PATH")
        return ""
    try:
        import pymupdf
        import pytesseract
        from PIL import Image
    except ImportError:
        return ""

    parts: list[str] = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            for page in doc:
                pix = page.get_pixmap(dpi=200)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                t = pytesseract.image_to_string(img, lang="eng")
                if t.strip():
                    parts.append(t.strip())
    except Exception as exc:  # noqa: BLE001
        logger.warning("OCR fallback failed: %s", exc)
    return "\n\n".join(parts)


def extract_from_pdf(data: bytes) -> str:
    """Extract text from a PDF, preferring paragraph-aware *blocks* mode."""
    text = ""
    pages = 0

    # Primary: blocks mode (paragraph-faithful).
    try:
        text, pages = _extract_pdf_pymupdf_blocks(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("pymupdf blocks mode failed, falling back: %s", exc)

    # Secondary: PyMuPDF text mode in case blocks came back unusably thin.
    if pages == 0 or len(text) < pages * 40:
        try:
            alt_text, alt_pages = _extract_pdf_pymupdf(data)
            if len(alt_text) > len(text):
                logger.info(
                    "blocks mode thin (%d chars), text mode produced %d",
                    len(text),
                    len(alt_text),
                )
                text = alt_text
                pages = max(pages, alt_pages)
        except Exception as exc:  # noqa: BLE001
            logger.warning("pymupdf text mode fallback failed: %s", exc)

    # Tertiary: pdfplumber.
    if pages == 0 or len(text) < pages * 40:
        try:
            alt_text, alt_pages = _extract_pdf_pdfplumber(data)
            if len(alt_text) > len(text):
                text = alt_text
                pages = max(pages, alt_pages)
        except Exception as exc:  # noqa: BLE001
            logger.warning("pdfplumber fallback failed: %s", exc)

    # Last resort: OCR (likely scanned PDF).
    if pages > 0 and len(text) < pages * PDF_OCR_TRIGGER_CHARS_PER_PAGE:
        ocr_text = _ocr_pdf_pages(data)
        if len(ocr_text) > len(text):
            logger.info("OCR fallback produced %d chars (was %d)", len(ocr_text), len(text))
            text = ocr_text

    return clean_text(text)


# ---------------------------------------------------------------------------
# DOCX / image / text extraction
# ---------------------------------------------------------------------------


def extract_from_docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    # Also pull table cell text — research papers sometimes embed tables.
    for tbl in doc.tables:
        for row in tbl.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)
    return clean_text("\n\n".join(parts))


def extract_from_image(data: bytes) -> str:
    import pytesseract
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    text = pytesseract.image_to_string(image, lang="eng")
    return clean_text(text)


def extract_from_text(data: bytes) -> str:
    for enc in ("utf-8", "utf-16", "gb18030", "latin-1"):
        try:
            return clean_text(data.decode(enc).strip())
        except UnicodeDecodeError:
            continue
    return clean_text(data.decode("utf-8", errors="ignore").strip())


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def extract_text(filename: str, data: bytes) -> Tuple[str, str]:
    """Return (file_type, extracted_text). Raises ValueError on unsupported.

    Robust to misnamed files: a markdown saved as .docx, or a JPEG saved as
    .png are routed by their magic bytes, not their extension.
    """
    ftype = detect_file_type(filename, data)

    if ftype == "pdf":
        return "pdf", extract_from_pdf(data)
    if ftype == "docx":
        try:
            return "docx", extract_from_docx(data)
        except Exception as exc:  # noqa: BLE001
            # Some files have .docx extension but are actually plain text /
            # markdown — try a text decode rescue before giving up.
            text = extract_from_text(data)
            if text:
                return "text", text
            raise ValueError(f"Failed to parse docx and not decodable as text: {exc}")
    if ftype == "image":
        return "image", extract_from_image(data)
    if ftype == "text":
        return "text", extract_from_text(data)

    raise ValueError(f"Unsupported file type for: {filename}")


# ---------------------------------------------------------------------------
# Paragraph segmentation (shared across analyzers + frontend contracts)
# ---------------------------------------------------------------------------


def paragraph_split(text: str) -> list[str]:
    """Split cleaned text into paragraphs on blank lines.

    This is the *single source of truth* for paragraph segmentation: the
    translation analyzer uses it to derive the canonical paragraph list,
    and the frontend mirrors the same regex (``/\\n\\s*\\n/``) so paragraph
    indices line up 1:1 across the system.
    """
    if not text:
        return []
    parts = re.split(r"\n\s*\n", text.strip())
    return [p.strip() for p in parts if p.strip()]
