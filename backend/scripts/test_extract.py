"""Smoke test for extract.py against arbitrary user files.

Usage:
    python backend/scripts/test_extract.py "<path1>" "<path2>" ...

Outputs a one-line summary per file and saves the full extracted text to
./data/extracted/<basename>.txt for inspection.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

# Make backend/app importable
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.extract import extract_text, is_supported  # noqa: E402

# Force UTF-8 stdout so the preview line (which may contain Unicode such as
# U+2217 "∗") doesn't blow up on Windows code page 936 consoles.
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

OUT_DIR = ROOT / "data" / "extracted"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def english_ratio(text: str) -> float:
    if not text:
        return 0.0
    ascii_letters = sum(1 for c in text if c.isascii() and c.isalpha())
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    total = ascii_letters + cjk
    return ascii_letters / total if total else 0.0


def safe_name(stem: str) -> str:
    """ASCII-safe name with a short hash suffix so different Chinese-named
    sources don't collide on a common '_' name."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem)[:80]
    h = hashlib.md5(stem.encode("utf-8")).hexdigest()[:6]
    return f"{base}-{h}" if base.strip("_.-") else h


def main(paths: list[str]) -> int:
    rows: list[tuple[str, str, int, float, str]] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            rows.append((p.name, "missing", 0, 0.0, ""))
            continue
        if not is_supported(p.name):
            rows.append((p.name, "unsupported", 0, 0.0, p.suffix))
            continue
        try:
            data = p.read_bytes()
            ftype, text = extract_text(p.name, data)
            text = text or ""
            out = OUT_DIR / (safe_name(p.stem) + ".txt")
            out.write_text(text, encoding="utf-8")
            rows.append((p.name, ftype, len(text), english_ratio(text), str(out)))
        except Exception as exc:  # noqa: BLE001
            rows.append((p.name, "error", 0, 0.0, repr(exc)))

    print(f"{'file':<60} {'type':<10} {'chars':>8} {'en%':>6}  preview")
    print("-" * 110)
    for name, ftype, length, ratio, extra in rows:
        if ftype in {"missing", "unsupported", "error"}:
            print(f"{name[:60]:<60} {ftype:<10} {length:>8} {0.0:>5.0%}  {extra}")
            continue
        out_path = Path(extra)
        preview = ""
        try:
            preview = out_path.read_text(encoding="utf-8")[:140].replace("\n", " ")
        except Exception:
            pass
        print(f"{name[:60]:<60} {ftype:<10} {length:>8} {ratio:>5.0%}  {preview}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
