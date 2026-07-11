"""Smoke test: run the contract-review analyzer end-to-end on a sample
contract text, against the real DeepSeek API.

This is the script you run to eyeball prompt-output quality before / after
prompt tweaks. It bypasses the FastAPI layer entirely (no DB, no SSE, no
pipeline) so the failure surface is just ``analyze_contract`` + DeepSeek.

Usage:
    python backend/scripts/smoke_contract_review.py [<path-to-contract.txt>]

If no path is given, defaults to ``samples/sample_lease.txt`` which ships
with deliberate red flags (3-month deposit, single-side termination,
10x late-rent penalty, missing dispute-resolution clause, etc.) — a
healthy run should flag at least 3 high-severity clauses and at least 2
missing clauses.

Environment:
    - DEEPSEEK_API_KEY must be set (``.env`` is auto-loaded).
    - DEEPSEEK_BASE_URL / DEEPSEEK_MODEL optional, falls back to defaults.

Optional flags:
    --as <role>     Run with a user-perspective hint, e.g. ``--as 承租人``
                    to ask the analyzer to argue from the tenant's side.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

# Make ``app`` importable when run directly from anywhere.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.analyzers import analyze_contract  # noqa: E402
from app.llm import record_usage  # noqa: E402


DEFAULT_SAMPLE = ROOT / "samples" / "sample_lease.txt"


def _format_overview(overview: dict) -> str:
    lines = [
        "─" * 60,
        "OVERVIEW",
        "─" * 60,
        f"  类型     : {overview.get('contract_type', '')}",
        f"  整体判断 : {overview.get('overall_fairness', '')}",
        f"  一句话   : {overview.get('tldr', '')}",
        f"  当事人   :",
    ]
    for p in overview.get("parties") or []:
        role = p.get("role") or "?"
        name = p.get("name") or "?"
        nature = p.get("nature") or ""
        mark = " ← 我" if p.get("is_user") else ""
        suffix = f" [{nature}]" if nature else ""
        lines.append(f"    - {role}: {name}{suffix}{mark}")
    if overview.get("contract_value"):
        lines.append(f"  金额     : {overview['contract_value']}")
    if overview.get("contract_period"):
        lines.append(f"  期限     : {overview['contract_period']}")
    if overview.get("jurisdiction"):
        lines.append(f"  管辖     : {overview['jurisdiction']}")
    lines.append(
        f"  风险数   : 高={overview.get('risk_count_high', 0)} "
        f"中={overview.get('risk_count_medium', 0)} "
        f"缺失={overview.get('missing_count', 0)}"
    )
    return "\n".join(lines)


def _format_clauses(clauses: list[dict]) -> str:
    if not clauses:
        return "─" * 60 + "\nCLAUSES (none)\n" + "─" * 60
    out = ["─" * 60, f"CLAUSES ({len(clauses)})", "─" * 60]
    for c in clauses:
        out.append(
            f"  [{c.get('severity', '?')}] {c.get('clause_number', '')} "
            f"· {c.get('clause_title') or ''} · {c.get('issue_type', '')}"
        )
        explanation = (c.get("explanation") or "").strip()
        if explanation:
            out.append(f"    说明: {explanation}")
        rev = (c.get("suggested_revision") or "").strip()
        if rev:
            out.append(f"    建议: {rev[:160]}{'…' if len(rev) > 160 else ''}")
        basis = (c.get("legal_basis") or "").strip()
        if basis:
            out.append(f"    依据: {basis}")
        out.append("")
    return "\n".join(out)


def _format_missing(missing: list[dict]) -> str:
    if not missing:
        return "─" * 60 + "\nMISSING (none)\n" + "─" * 60
    out = ["─" * 60, f"MISSING ({len(missing)})", "─" * 60]
    for m in missing:
        out.append(
            f"  [{m.get('severity', '?')}] {m.get('clause_name', '')}"
        )
        why = (m.get("why_needed") or "").strip()
        if why:
            out.append(f"    原因: {why}")
        out.append("")
    return "\n".join(out)


def _format_summary(summary: str) -> str:
    return "─" * 60 + "\nSUMMARY\n" + "─" * 60 + "\n" + (summary or "(空)")


def _format_usage(usage_dict: dict) -> str:
    out = ["─" * 60, "USAGE", "─" * 60]
    out.append(
        f"  total = {usage_dict['total_tokens']} tokens "
        f"({usage_dict['prompt_tokens']} prompt + "
        f"{usage_dict['completion_tokens']} completion) · "
        f"{usage_dict['calls']} call(s) · "
        f"{usage_dict['elapsed_ms']/1000:.1f}s"
    )
    by_stage = usage_dict.get("by_stage") or {}
    for name, sub in by_stage.items():
        out.append(
            f"    [{name}] {sub['total_tokens']} tok / "
            f"{sub['calls']} call(s) / "
            f"{sub['elapsed_ms']/1000:.1f}s"
        )
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "path",
        nargs="?",
        default=str(DEFAULT_SAMPLE),
        help=f"contract text file (default: {DEFAULT_SAMPLE.relative_to(ROOT)})",
    )
    parser.add_argument(
        "--as",
        dest="user_role",
        default=None,
        help="role of the user (e.g. 承租人 / 出租人 / 乙方) for perspective-aware summary",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="dump full JSON result at the end instead of formatted view",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s :: %(message)s",
    )

    text_path = Path(args.path)
    if not text_path.exists():
        print(f"error: {text_path} does not exist", file=sys.stderr)
        sys.exit(2)

    text = text_path.read_text(encoding="utf-8")
    print(f"loaded {text_path} ({len(text)} chars)")
    if args.user_role:
        print(f"user perspective: {args.user_role}")
    print()

    async def _run() -> None:
        t0 = time.monotonic()
        with record_usage() as usage:
            result = await analyze_contract(text, user_party_role=args.user_role)
        elapsed_s = time.monotonic() - t0

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return

        print(_format_overview(result["overview"]))
        print()
        print(_format_clauses(result["clauses"]))
        print(_format_missing(result["missing_clauses"]))
        print()
        print(_format_summary(result["summary"]))
        print()
        print(_format_usage(usage.to_dict()))
        print()
        print(f"wall clock: {elapsed_s:.1f}s")

    asyncio.run(_run())


if __name__ == "__main__":
    main()
