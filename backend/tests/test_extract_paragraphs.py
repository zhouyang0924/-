"""Tests for :mod:`app.extract` paragraph segmentation.

Paragraph segmentation is the input the contract-review analyzer relies
on for clause-level splitting and offset bookkeeping, and the frontend's
``splitParagraphs`` must agree with it index-by-index. This file pins
down that contract:

1. ``paragraph_split`` is the single source of truth — same input always
   yields the same paragraph count.
2. Single newlines inside a paragraph are soft-wrap and get reflowed.
3. Blank lines, terminal punctuation followed by a capital, list /
   heading markers and ALL-CAPS section labels all create boundaries.
"""

from __future__ import annotations

from app.extract import (
    _is_paragraph_break,
    _merge_soft_breaks,
    paragraph_split,
)


# ---------------------------------------------------------------------------
# paragraph_split
# ---------------------------------------------------------------------------


def test_paragraph_split_basic_blank_lines():
    text = "Para one is here.\n\nPara two starts.\n\nPara three."
    assert paragraph_split(text) == [
        "Para one is here.",
        "Para two starts.",
        "Para three.",
    ]


def test_paragraph_split_strips_and_filters_empty():
    text = "\n\n  First.  \n\n\n\n\tSecond.\n\n   \n\nThird.\n\n"
    paras = paragraph_split(text)
    assert paras == ["First.", "Second.", "Third."]


def test_paragraph_split_idempotent_after_merge():
    """Re-splitting the joined output must give the same list back —
    this is what guarantees frontend & backend agree on indexes."""
    text = "A first paragraph.\n\nA second.\n\nA third."
    paras = paragraph_split(text)
    joined = "\n\n".join(paras)
    assert paragraph_split(joined) == paras


def test_paragraph_split_empty_input():
    assert paragraph_split("") == []
    assert paragraph_split("   \n\n  \n") == []
    assert paragraph_split(None) == []  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# _merge_soft_breaks
# ---------------------------------------------------------------------------


def test_merge_soft_breaks_reflows_mid_sentence_wrap():
    text = "This is\na soft\nwrap example."
    out = _merge_soft_breaks(text)
    assert out == "This is a soft wrap example."


def test_merge_soft_breaks_keeps_paragraph_boundary_after_period_and_capital():
    text = "First sentence ends here.\nSecond sentence begins."
    out = _merge_soft_breaks(text)
    # The terminal-punct + capital combo is the canonical paragraph break.
    assert "\n\n" in out
    assert out.startswith("First sentence ends here.")
    assert out.endswith("Second sentence begins.")


def test_merge_soft_breaks_preserves_blank_separator():
    """Lines already separated by a blank line stay separated."""
    text = "Paragraph A.\n\nParagraph B."
    out = _merge_soft_breaks(text)
    paras = paragraph_split(out)
    assert paras == ["Paragraph A.", "Paragraph B."]


def test_merge_soft_breaks_hyphenated_line_wrap_joined():
    """The classic PDF artefact: ``hy-\nphenation`` joins to ``hyphenation``."""
    text = "differen-\ntiation matters."
    out = _merge_soft_breaks(text)
    assert "differentiation matters" in out
    assert "differen-" not in out
    assert "-\n" not in out


# ---------------------------------------------------------------------------
# _is_paragraph_break
# ---------------------------------------------------------------------------


def test_is_paragraph_break_terminal_punct_then_capital():
    assert _is_paragraph_break("Some sentence.", "Next One starts.") is True
    # Question mark + capital
    assert _is_paragraph_break("Really?", "Yes it does.") is True


def test_is_paragraph_break_continues_lowercase_after_no_punct():
    # No terminal punctuation, lowercase follow-on → soft wrap, not a break.
    assert _is_paragraph_break("a soft", "wrap line") is False


def test_is_paragraph_break_list_marker_creates_break():
    assert _is_paragraph_break("end of intro.", "1. First item") is True
    assert _is_paragraph_break("end.", "- bullet text") is True


def test_is_paragraph_break_all_caps_heading_creates_break():
    assert _is_paragraph_break("body text.", "METHODS") is True
    assert _is_paragraph_break("body text.", "MATERIALS AND METHODS") is True


def test_is_paragraph_break_empty_next_line_creates_break():
    assert _is_paragraph_break("anything", "") is True
