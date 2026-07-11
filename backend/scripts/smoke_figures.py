"""Smoke test: run figure extraction on a real contract PDF, print summary.

Usage:
    python backend/scripts/smoke_figures.py "<path-to-contract.pdf>"

For contracts this is mostly useful when the document includes attached
floor plans, equipment lists, or stamped/signature pages.
"""
from __future__ import annotations
import sys
from pathlib import Path

# Make ``app`` importable when run directly from anywhere.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.extract_figures import extract_figures_from_pdf, cited_figure_numbers


def main() -> None:
    if len(sys.argv) <= 1:
        print(
            "usage: smoke_figures.py <path-to-pdf>\n"
            "  e.g. smoke_figures.py samples/lease_contract.pdf",
            file=sys.stderr,
        )
        sys.exit(2)
    target = sys.argv[1]
    pdf = Path(target).read_bytes()
    out_dir = Path(".pytest_data/figures_smoke")
    out_dir.mkdir(parents=True, exist_ok=True)
    figs = extract_figures_from_pdf(pdf, out_dir)
    print(f"figures extracted: {len(figs)}")
    for f in figs:
        cap = (f["caption"] or "")[:90]
        print(
            f"  Fig {f['number']:>2} | page {f['page']:>2} | "
            f"{f['width']}x{f['height']} | rendered={f['rendered']} | {cap}"
        )
    print()
    sample = "We show in Fig. 1 that ... and Figure 3 also confirms. Refer to fig 7 again."
    print("citation scan:", cited_figure_numbers(sample))


if __name__ == "__main__":
    main()
