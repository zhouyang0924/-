"""Offline tests for ``app.llm`` token-usage telemetry.

We never call DeepSeek — we monkeypatch the underlying ``AsyncOpenAI``
client so we can deliver a synthetic ``CompletionUsage`` payload and
verify the accumulator + contextvars do the right thing.
"""

from __future__ import annotations

import asyncio
from typing import Any, List

import pytest

from app import llm as llm_module
from app.llm import (
    LLM,
    UsageAccumulator,
    record_usage,
    usage_stage,
)


# ---------------------------------------------------------------------------
# Fake OpenAI client
# ---------------------------------------------------------------------------


class _FakeUsage:
    def __init__(self, prompt: int, completion: int, total: int) -> None:
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.total_tokens = total


class _FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content: str, usage: _FakeUsage | None) -> None:
        self.choices = [_FakeChoice(content)]
        self.usage = usage


class _FakeCompletions:
    """Stand-in for ``client.chat.completions``. Each call pops the next
    canned response off the queue, so tests control exactly what each
    LLM call returns."""

    def __init__(self, responses: List[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.received: List[dict] = []

    async def create(self, **kwargs: Any) -> _FakeResponse:
        self.received.append(kwargs)
        if not self._responses:
            raise AssertionError("FakeCompletions ran out of canned responses")
        return self._responses.pop(0)


class _FakeChat:
    def __init__(self, completions: _FakeCompletions) -> None:
        self.completions = completions


class _FakeClient:
    def __init__(self, completions: _FakeCompletions) -> None:
        self.chat = _FakeChat(completions)


def _build_llm(responses: List[_FakeResponse]) -> tuple[LLM, _FakeCompletions]:
    """Build an ``LLM`` whose underlying OpenAI client is a fake.

    Bypasses ``LLM.__init__``'s API-key check by instantiating via
    ``object.__new__`` and wiring the attributes ourselves — this keeps
    the test runnable without a configured ``DEEPSEEK_API_KEY``.
    """
    completions = _FakeCompletions(responses)
    llm = object.__new__(LLM)  # type: ignore[misc]
    llm._client = _FakeClient(completions)  # type: ignore[attr-defined]
    llm._model = "deepseek-chat"  # type: ignore[attr-defined]
    llm._reasoner_model = "deepseek-reasoner"  # type: ignore[attr-defined]
    return llm, completions


# ---------------------------------------------------------------------------
# UsageAccumulator unit tests
# ---------------------------------------------------------------------------


def test_accumulator_starts_empty() -> None:
    acc = UsageAccumulator()
    assert acc.prompt_tokens == 0
    assert acc.completion_tokens == 0
    assert acc.total_tokens == 0
    assert acc.calls == 0
    assert acc.elapsed_ms == 0
    assert acc.by_stage == {}


def test_accumulator_add_with_stage() -> None:
    acc = UsageAccumulator()
    acc.add(_FakeUsage(100, 50, 150), elapsed_ms=400, stage="contract_review")
    acc.add(_FakeUsage(80, 20, 100), elapsed_ms=200, stage="contract_review")
    acc.add(_FakeUsage(10, 5, 15), elapsed_ms=50, stage="figures_analysis")

    assert acc.prompt_tokens == 190
    assert acc.completion_tokens == 75
    assert acc.total_tokens == 265
    assert acc.calls == 3
    assert acc.elapsed_ms == 650

    cr = acc.by_stage["contract_review"]
    assert cr.prompt_tokens == 180
    assert cr.completion_tokens == 70
    assert cr.calls == 2

    fa = acc.by_stage["figures_analysis"]
    assert fa.prompt_tokens == 10
    assert fa.calls == 1


def test_accumulator_handles_missing_usage_object() -> None:
    """DeepSeek occasionally omits ``usage`` on prompt-cache hits;
    ``add`` must not crash and should still bump ``calls`` + elapsed_ms."""
    acc = UsageAccumulator()
    acc.add(None, elapsed_ms=120)
    assert acc.prompt_tokens == 0
    assert acc.calls == 1
    assert acc.elapsed_ms == 120


def test_accumulator_synthesises_total_when_missing() -> None:
    """If the provider returns prompt/completion but ``total=0`` (some
    OSS gateways do this), we should fall back to prompt+completion so
    the operator-visible total stays accurate."""
    acc = UsageAccumulator()
    acc.add(_FakeUsage(40, 60, 0), elapsed_ms=10)
    assert acc.total_tokens == 100


def test_accumulator_to_dict_round_trip() -> None:
    acc = UsageAccumulator()
    acc.add(_FakeUsage(5, 7, 12), elapsed_ms=100, stage="s1")
    d = acc.to_dict()
    assert d["total_tokens"] == 12
    assert d["calls"] == 1
    assert d["by_stage"]["s1"]["total_tokens"] == 12


# ---------------------------------------------------------------------------
# LLM.chat integration with record_usage / usage_stage
# ---------------------------------------------------------------------------


async def test_chat_updates_active_accumulator() -> None:
    llm, _comp = _build_llm(
        [_FakeResponse("ok", _FakeUsage(123, 45, 168))]
    )
    with record_usage() as acc:
        out = await llm.chat("sys", "user")
    assert out == "ok"
    assert acc.calls == 1
    assert acc.prompt_tokens == 123
    assert acc.completion_tokens == 45
    assert acc.total_tokens == 168
    assert acc.elapsed_ms >= 0


async def test_chat_attributes_to_stage_tag() -> None:
    llm, _comp = _build_llm(
        [
            _FakeResponse("a", _FakeUsage(10, 5, 15)),
            _FakeResponse("b", _FakeUsage(20, 10, 30)),
            _FakeResponse("c", _FakeUsage(1, 1, 2)),
        ]
    )
    with record_usage() as acc:
        with usage_stage("contract_review"):
            await llm.chat("sys", "user")
            await llm.chat("sys", "user")
        with usage_stage("figures_analysis"):
            await llm.chat("sys", "user")
        # call outside any stage — lands in totals only
        # (no extra response queued; skip)
    assert acc.total_tokens == 47
    assert acc.by_stage["contract_review"].total_tokens == 45
    assert acc.by_stage["figures_analysis"].total_tokens == 2


async def test_record_usage_is_no_op_when_unbound() -> None:
    """``LLM.chat`` outside a ``record_usage`` block must not crash and
    must not leak state into any future block."""
    llm, _comp = _build_llm(
        [
            _FakeResponse("unbound", _FakeUsage(99, 99, 198)),
            _FakeResponse("bound", _FakeUsage(1, 2, 3)),
        ]
    )
    # Outside any record_usage — accumulator is None, nothing to update.
    out = await llm.chat("sys", "user")
    assert out == "unbound"

    # Bound — only this call should be counted.
    with record_usage() as acc:
        await llm.chat("sys", "user")
    assert acc.calls == 1
    assert acc.total_tokens == 3


async def test_contextvar_inheritance_across_gather() -> None:
    """Tasks created with ``asyncio.gather`` inside a ``record_usage``
    block should still attribute to the same accumulator — that's the
    whole point of using contextvars here."""
    llm, _comp = _build_llm(
        [
            _FakeResponse("a", _FakeUsage(10, 5, 15)),
            _FakeResponse("b", _FakeUsage(20, 10, 30)),
            _FakeResponse("c", _FakeUsage(30, 15, 45)),
        ]
    )

    async def one_call() -> str:
        return await llm.chat("sys", "user")

    with record_usage() as acc:
        with usage_stage("contract_review"):
            await asyncio.gather(one_call(), one_call(), one_call())

    assert acc.calls == 3
    assert acc.total_tokens == 90
    assert acc.by_stage["contract_review"].calls == 3


def test_record_usage_resets_contextvar_on_exit() -> None:
    """After the ``with`` block the contextvar must be cleared so a
    subsequent unbound call doesn't accidentally bleed into the old
    accumulator."""
    with record_usage() as acc:
        assert llm_module._usage_ctx.get() is acc
    assert llm_module._usage_ctx.get() is None
