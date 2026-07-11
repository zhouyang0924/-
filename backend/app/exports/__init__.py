"""Server-side report exporters.

Two concrete formats today, both keyed off the same in-memory shape
(:class:`Task` + a public ``result_contract`` dict):

- :mod:`.docx_export` — editable Word document, the primary commercial
  deliverable (lawyers / 法务 want to track-change the suggested
  revisions).
- :mod:`.pdf_export`  — read-only PDF for clients / archives, with
  built-in CJK font so Chinese contract findings render correctly
  without an external TTF dependency.

Both expose a single ``build_*_report(task, result_contract) -> bytes``
function so router code can stay format-agnostic.
"""

from .docx_export import build_docx_report
from .pdf_export import build_pdf_report

__all__ = ["build_docx_report", "build_pdf_report"]
