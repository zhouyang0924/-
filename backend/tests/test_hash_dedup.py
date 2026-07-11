"""Tests for content-hash based upload dedup helpers."""

from __future__ import annotations

from app.routers.tasks import _hash_text


def test_hash_text_deterministic():
    """Same input -> same hash. (Required for the dedup lookup to ever hit.)"""
    assert _hash_text("hello world") == _hash_text("hello world")


def test_hash_text_distinguishes_different_inputs():
    assert _hash_text("hello world") != _hash_text("hello world!")


def test_hash_text_handles_unicode():
    """Hash should work on non-ASCII (Chinese papers, accented names...)."""
    a = _hash_text("我们提出了一种新的方法")
    b = _hash_text("我们提出了一种新的方法")
    c = _hash_text("我们提出了一种新方法")
    assert a == b
    assert a != c


def test_hash_text_returns_64_hex_chars():
    """SHA-256 hex digest is always 64 chars; downstream code may rely on this."""
    h = _hash_text("anything")
    assert len(h) == 64
    assert all(ch in "0123456789abcdef" for ch in h)
