"""Figure extraction for PDFs.

The job: turn a PDF into a list of ``Figure`` records with cropped PNGs so
the frontend can show each figure next to the SCI section that cites it.

Strategy (MVP, no ML):

1. Use PyMuPDF's ``page.get_text("dict")`` to enumerate text blocks with
   their bounding boxes. Match ``Figure N:`` / ``Fig. N.`` / ``Fig N``
   patterns on the *first line* of each block to find captions.
2. For each detected caption, locate the raster image whose bbox sits
   directly above the caption on the same page (this is the dominant
   layout in scientific papers). If no raster image is in that region —
   common for matplotlib-style vector figures — render the page region
   above the caption as a PNG fallback so we still get *something*
   visible to the reader.
3. De-dup by figure number, keeping the entry with the longest caption
   (a caption that wraps onto a later page would otherwise overwrite
   the real one with a stub like "Fig. 3").
4. Persist each figure as ``fig_{N}.png`` under
   ``{data_dir}/figures/{task_id}/``. The frontend asks for them at
   ``GET /api/tasks/{id}/figures/{filename}``.

This module performs no LLM calls and no network I/O — it's pure
PyMuPDF + Pillow.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


# Maximum dimension (px) for a rendered fallback figure. Larger crops get
# downscaled before save to keep payloads modest.
_MAX_RENDER_SIDE = 1600
# DPI used when rendering the page region above a caption (for vector
# figures with no embedded raster). 144 ≈ 2x screen density.
_RENDER_DPI = 144
# Distance (in PDF points) within which an image bbox above a caption is
# considered "attached" to it.
_VERTICAL_ATTACH_TOL = 60.0
# Minimum image area (PDF points squared) to be considered a real figure
# rather than a logo / decorative ornament.
_MIN_IMAGE_AREA = 6000.0


# ``Figure 1: Caption text.``  /  ``Fig. 3 - Caption text.``
# Captures the figure number and the rest of the caption line (the prompt
# does the work of trimming trailing legend / "Source: ..." cruft for us).
_CAPTION_RE = re.compile(
    r"^\s*(?:Figure|Fig\.?)\s*([0-9]{1,3})\s*[\.:\)\-–—]\s*(.+?)\s*$",
    re.IGNORECASE,
)


@dataclass
class Figure:
    """A single extracted figure with its cropped PNG on disk."""

    number: int
    caption: str
    page: int  # 0-indexed
    file_name: str  # relative to the task's figures directory
    width: int
    height: int
    # ``rendered`` flags fallback crops (no embedded raster found) so the
    # frontend can downplay them slightly if it wants.
    rendered: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _block_lines(block: dict[str, Any]) -> list[str]:
    """Return per-line text strings within a PyMuPDF ``dict``-mode block."""
    out: list[str] = []
    for line in block.get("lines", []):
        spans = [s.get("text", "") for s in line.get("spans", [])]
        joined = "".join(spans).strip()
        if joined:
            out.append(joined)
    return out


def _match_caption(line: str) -> Optional[Tuple[int, str]]:
    m = _CAPTION_RE.match(line)
    if not m:
        return None
    try:
        return int(m.group(1)), m.group(2).strip()
    except ValueError:
        return None


# Continuation heuristic: a line that *looks like* the start of a new
# logical chunk (section heading, numbered list item, body paragraph
# beginning with a capitalised word) should NOT be absorbed into the
# preceding caption.
_CONTINUATION_BLOCKERS = (
    re.compile(r"^\s*\d+(?:\.\d+)+\s+[A-Z]"),         # "3.1 Data collection"
    re.compile(r"^\s*[A-Z][A-Z ]{2,}$"),               # "METHODS"
    re.compile(r"^\s*(?:Figure|Fig\.?|Table)\s*\d+"),  # next figure/table
    re.compile(r"^\s*(?:Abstract|Introduction|Methods|Results|"
               r"Discussion|Conclusion|References)\b", re.IGNORECASE),
)


def _is_caption_continuation(line: str) -> bool:
    """Return True if ``line`` *can* continue the previous caption line."""
    if not line:
        return False
    for blocker in _CONTINUATION_BLOCKERS:
        if blocker.match(line):
            return False
    return True


def _assemble_caption(head_body: str, follow_lines: list[str]) -> str:
    """Glue caption head with follow-up lines until a section / new figure
    boundary or until the head sentence ends with a period.
    """
    pieces = [head_body]
    # If the head already ends with a sentence terminator, that's the whole
    # caption — captions are commonly a single declarative sentence.
    if head_body.rstrip().endswith((".", "!", "?")):
        return head_body
    for ln in follow_lines:
        if not _is_caption_continuation(ln):
            break
        pieces.append(ln)
        if ln.rstrip().endswith((".", "!", "?")):
            break
    caption = " ".join(pieces).strip()
    # Hard cap so a malformed PDF never produces a paragraph-length caption.
    if len(caption) > 400:
        caption = caption[:400].rstrip() + "…"
    return caption


def _bbox_area(bbox: Sequence[float]) -> float:
    x0, y0, x1, y1 = bbox
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _attached_image(
    caption_bbox: Sequence[float],
    images: List[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Find the raster image whose bbox sits directly above ``caption_bbox``.

    "Directly above" = the image's bottom edge ends within
    ``_VERTICAL_ATTACH_TOL`` points of the caption's top edge AND the
    image's horizontal span overlaps the caption's horizontal span.
    """
    cx0, cy0, cx1, _cy1 = caption_bbox
    best: Optional[dict[str, Any]] = None
    best_gap = float("inf")
    for img in images:
        ix0, iy0, ix1, iy1 = img["bbox"]
        if _bbox_area(img["bbox"]) < _MIN_IMAGE_AREA:
            continue
        gap = cy0 - iy1  # positive when image is above caption
        if gap < 0 or gap > _VERTICAL_ATTACH_TOL:
            continue
        # horizontal overlap check
        h_overlap = min(cx1, ix1) - max(cx0, ix0)
        if h_overlap <= 0:
            continue
        if gap < best_gap:
            best = img
            best_gap = gap
    return best


def _render_page_region(
    page: Any,  # fitz.Page — kept loose to avoid importing fitz at module top
    bbox: Sequence[float],
    dpi: int = _RENDER_DPI,
) -> Tuple[bytes, int, int]:
    """Render ``bbox`` of ``page`` to a PNG byte string at ``dpi``."""
    import fitz  # local import keeps cold-start light

    matrix = fitz.Matrix(dpi / 72, dpi / 72)
    clip = fitz.Rect(*bbox)
    pix = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
    return pix.tobytes("png"), pix.width, pix.height


def _save_image_xref(
    doc: Any,
    xref: int,
    dst_path: Path,
) -> Tuple[int, int]:
    """Persist a PDF image object by xref, converting CMYK → RGB if needed.

    Returns ``(width, height)`` of the saved PNG.
    """
    import fitz

    pix = fitz.Pixmap(doc, xref)
    try:
        if pix.n - pix.alpha >= 4:  # CMYK
            pix = fitz.Pixmap(fitz.csRGB, pix)
        # Downscale very large embeds so DB / network stays tidy
        if max(pix.width, pix.height) > _MAX_RENDER_SIDE:
            scale = _MAX_RENDER_SIDE / max(pix.width, pix.height)
            mat = fitz.Matrix(scale, scale)
            # Re-rasterise via a new pixmap of scaled dims
            pix = fitz.Pixmap(pix, 0)  # ensure no alpha for jpegify
            pix = fitz.Pixmap(pix, mat)  # type: ignore[arg-type]
        pix.save(str(dst_path))
        return pix.width, pix.height
    finally:
        pix = None  # noqa: F841 — release C-level resources eagerly


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def extract_figures_from_pdf(
    pdf_bytes: bytes, output_dir: Path
) -> List[dict[str, Any]]:
    """Extract figures + captions; persist PNGs into ``output_dir``.

    Parameters
    ----------
    pdf_bytes:
        Raw PDF content.
    output_dir:
        Directory to write ``fig_{N}.png`` files into. Created if missing.

    Returns
    -------
    A list of figure metadata dicts (one per figure). Empty list when no
    captions are detected — never raises just because the heuristics
    found nothing.
    """
    try:
        import fitz
    except ImportError:
        logger.warning("PyMuPDF not installed; figure extraction skipped")
        return []

    output_dir.mkdir(parents=True, exist_ok=True)

    figures_by_num: dict[int, Figure] = {}

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        logger.warning("figure extract: open failed: %s", exc)
        return []

    try:
        for page_idx, page in enumerate(doc):
            try:
                text_dict = page.get_text("dict")
            except Exception as exc:  # noqa: BLE001
                logger.warning("figure extract: page %d text failed: %s", page_idx, exc)
                continue
            # PyMuPDF >=1.18 exposes image info via this helper
            try:
                images = page.get_image_info(xrefs=True) or []
            except Exception:  # noqa: BLE001
                images = []
            # Normalise bbox tuples (PyMuPDF returns Rect objects)
            for img in images:
                if "bbox" in img and hasattr(img["bbox"], "__iter__"):
                    img["bbox"] = tuple(img["bbox"])

            for block in text_dict.get("blocks", []):
                if block.get("type", 0) != 0:  # 0 = text, 1 = image
                    continue
                bbox = block.get("bbox") or [0, 0, 0, 0]
                lines = _block_lines(block)
                if not lines:
                    continue
                # Captions almost always start at the *first* line of the
                # block; if the head doesn't match, the block isn't a
                # caption and shouldn't be scanned line-by-line either.
                matched = _match_caption(lines[0])
                if matched is None:
                    continue
                num, head_body = matched
                caption_body = _assemble_caption(head_body, lines[1:])

                # Prefer attaching an embedded raster image directly above
                # the caption. If none, render the strip of page above
                # the caption as a fallback.
                rendered = False
                attached = _attached_image(bbox, images)
                file_name = f"fig_{num}.png"
                dst = output_dir / file_name
                try:
                    if attached is not None and attached.get("xref"):
                        w, h = _save_image_xref(doc, int(attached["xref"]), dst)
                    else:
                        # Render the area from page top down to just above
                        # the caption. Cap the strip to avoid grabbing the
                        # entire page text for caption-on-page-2 cases.
                        page_rect = page.rect
                        top = max(page_rect.y0, bbox[1] - 320)
                        bottom = max(top + 20, bbox[1] - 4)
                        clip_bbox = (
                            page_rect.x0 + 12,
                            top,
                            page_rect.x1 - 12,
                            bottom,
                        )
                        png_bytes, w, h = _render_page_region(page, clip_bbox)
                        dst.write_bytes(png_bytes)
                        rendered = True
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "figure extract: failed to materialise Fig %d on page %d: %s",
                        num,
                        page_idx,
                        exc,
                    )
                    continue

                prev = figures_by_num.get(num)
                # Keep the entry with the longest caption (often the
                # second copy of the same Figure N in a follow-up page
                # repeats just the number — we want the real text).
                if prev is None or len(caption_body) > len(prev.caption):
                    figures_by_num[num] = Figure(
                        number=num,
                        caption=caption_body,
                        page=page_idx,
                        file_name=file_name,
                        width=int(w),
                        height=int(h),
                        rendered=rendered,
                    )
    finally:
        doc.close()

    figures = sorted(figures_by_num.values(), key=lambda f: f.number)
    return [f.to_dict() for f in figures]


# ---------------------------------------------------------------------------
# Citation matching — finds "Fig. N" / "Figure N" references in body text
# ---------------------------------------------------------------------------


_REF_RE = re.compile(r"\b(?:Figure|Fig\.?)\s*([0-9]{1,3})", re.IGNORECASE)


def cited_figure_numbers(text: str) -> List[int]:
    """Return sorted-unique figure numbers cited in ``text``.

    Kept from the SCI-paper origin of this codebase. Currently unused by
    the contract-review pipeline (contracts rarely cite "Figure 3" in
    body text), but retained because it's cheap to keep and may be
    useful when contracts include numbered appendix references.
    """
    if not text:
        return []
    nums = {int(m.group(1)) for m in _REF_RE.finditer(text)}
    return sorted(nums)
