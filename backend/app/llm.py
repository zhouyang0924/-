"""DeepSeek (OpenAI-compatible) async client. Pure transport, no business logic.

Analyzers in `app.analyzers.*` build their own prompts and call ``LLM.chat()``.
Switching providers later only requires editing this module.

Reliability features
--------------------
- Per-request timeout (``REQUEST_TIMEOUT_S``): individual completions cannot
  hang forever — they raise ``APITimeoutError`` after this many seconds.
- Network-level retries (handled by the OpenAI SDK): transient 408 / 409 /
  429 / 5xx and connection errors are retried with exponential backoff up to
  ``MAX_RETRIES`` times.
- JSON-parse retries: when the model occasionally returns malformed JSON
  despite ``response_format={"type":"json_object"}``, we re-issue the call
  with a slightly bumped temperature so the model deviates from the bad path.

Reasoning model support
-----------------------
DeepSeek's ``deepseek-reasoner`` returns a separate ``reasoning_content``
channel alongside the normal ``content``. ``chat_stream_with_reasoning``
yields ``(kind, piece)`` tuples where ``kind`` is either ``"reasoning"``
(chain-of-thought tokens) or ``"content"`` (final answer tokens). The
``model`` argument lets callers pick the reasoner per-call without
mutating module-global state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, Literal, Optional, Tuple

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError

from .config import get_settings

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"


# How long a single LLM completion is allowed to take. DeepSeek's long
# JSON outputs (the contract overview + clause list) can legitimately
# take 30-60s; during peak hours the per-request queue can also push a
# normal call past 120s. We set a generous ceiling so the request does
# not hang the pipeline indefinitely while still tolerating real load
# spikes.
REQUEST_TIMEOUT_S: float = 180.0
# Network-level retries handled by the OpenAI SDK (exponential backoff).
MAX_RETRIES: int = 3
# Extra retries on top of the network layer for *application-level*
# failures: malformed JSON despite json_object mode, etc.
JSON_RETRY_ATTEMPTS: int = 2


def load_prompt(rel_path: str) -> str:
    """Load a prompt template by path relative to backend/app/prompts."""
    return (PROMPTS_DIR / rel_path).read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------------------
# Token-usage telemetry
#
# ``LLM.chat`` updates the accumulator currently bound to ``_usage_ctx`` after
# every successful completion, broken down by the stage tag (if any) on
# ``_stage_ctx``. The pipeline binds one accumulator per task so operations
# can read total spend off ``Task.progress["usage"]``.
#
# Contextvar inheritance: ``asyncio.create_task`` and ``asyncio.gather``
# both copy the current context, so a stage runner can set the stage tag
# once and every LLM call inside its sub-tasks attributes correctly.
# ---------------------------------------------------------------------------


@dataclass
class UsageAccumulator:
    """Total LLM usage observed while bound to a ``record_usage`` block.

    ``by_stage`` provides a per-stage breakdown — pipeline stages like
    ``contract_review`` / ``figures_analysis`` set a stage tag via
    :func:`usage_stage` so the totals can be attributed to individual
    pipeline phases for cost analysis.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    calls: int = 0
    elapsed_ms: int = 0
    by_stage: dict[str, "UsageAccumulator"] = field(default_factory=dict)

    def add(
        self,
        usage: Any,
        elapsed_ms: int,
        stage: Optional[str] = None,
    ) -> None:
        """Fold one completion's usage stats into this accumulator.

        ``usage`` is the ``CompletionUsage`` object the OpenAI SDK
        attaches to non-streaming responses (or ``None`` if the server
        omitted it, which DeepSeek occasionally does on cached prompts).
        """
        pt = ct = tt = 0
        if usage is not None:
            pt = int(getattr(usage, "prompt_tokens", 0) or 0)
            ct = int(getattr(usage, "completion_tokens", 0) or 0)
            tt = int(getattr(usage, "total_tokens", 0) or 0) or (pt + ct)
        ms = int(elapsed_ms)
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.total_tokens += tt
        self.calls += 1
        self.elapsed_ms += ms
        if stage:
            sub = self.by_stage.setdefault(stage, UsageAccumulator())
            sub.prompt_tokens += pt
            sub.completion_tokens += ct
            sub.total_tokens += tt
            sub.calls += 1
            sub.elapsed_ms += ms

    def to_dict(self) -> dict[str, Any]:
        """Render as a plain dict suitable for JSON persistence."""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "calls": self.calls,
            "elapsed_ms": self.elapsed_ms,
            "by_stage": {k: v.to_dict() for k, v in self.by_stage.items()},
        }


_usage_ctx: ContextVar[Optional[UsageAccumulator]] = ContextVar(
    "llm_usage_acc", default=None
)
_stage_ctx: ContextVar[Optional[str]] = ContextVar(
    "llm_usage_stage", default=None
)


@contextmanager
def record_usage(
    acc: Optional[UsageAccumulator] = None,
) -> Iterator[UsageAccumulator]:
    """Bind a usage accumulator to the current async context.

    Any ``LLM.chat`` call invoked inside the ``with`` block — including
    from inside nested ``asyncio.gather`` / ``asyncio.create_task`` calls
    — will update ``acc``. A new accumulator is created and returned if
    the caller doesn't pass one in.

    Usage::

        with record_usage() as usage:
            await analyze_contract(text)
        progress["usage"] = usage.to_dict()
    """
    if acc is None:
        acc = UsageAccumulator()
    token = _usage_ctx.set(acc)
    try:
        yield acc
    finally:
        _usage_ctx.reset(token)


@contextmanager
def usage_stage(name: str) -> Iterator[None]:
    """Tag the current async context with a pipeline-stage label so
    concurrent calls land in the right ``by_stage`` bucket of the active
    accumulator."""
    token = _stage_ctx.set(name)
    try:
        yield
    finally:
        _stage_ctx.reset(token)


def _is_reasoner(model: str) -> bool:
    """Heuristic: any model whose name contains ``reasoner`` (case-insensitive)
    is treated as a reasoning model. Covers ``deepseek-reasoner`` today and
    is forgiving of future variants such as ``deepseek-reasoner-r2``.
    """
    return "reasoner" in (model or "").lower()


StreamKind = Literal["reasoning", "content"]


class LLM:
    """Thin async wrapper around DeepSeek's OpenAI-compatible chat API."""

    def __init__(self) -> None:
        s = get_settings()
        if not s.deepseek_api_key:
            raise RuntimeError(
                "DEEPSEEK_API_KEY is not set. Configure it in .env first."
            )
        self._client = AsyncOpenAI(
            api_key=s.deepseek_api_key,
            base_url=s.deepseek_base_url,
            timeout=REQUEST_TIMEOUT_S,
            max_retries=MAX_RETRIES,
        )
        self._model = s.deepseek_model
        self._reasoner_model = s.deepseek_reasoner_model

    @property
    def default_model(self) -> str:
        return self._model

    @property
    def reasoner_model(self) -> str:
        return self._reasoner_model

    async def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        model: Optional[str] = None,
    ) -> str:
        """Single-shot chat completion.

        ``model`` overrides the configured default for this call; passing
        the reasoner model returns the *final* answer (content). The chain
        of thought is only available via ``chat_stream_with_reasoning``.
        """
        chosen_model = model or self._model
        kwargs: dict[str, Any] = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        # The reasoner model does not honour temperature / top_p / json_mode
        # (DeepSeek silently ignores them, but we keep the request body
        # clean for clarity and forward-compat).
        if not _is_reasoner(chosen_model):
            kwargs["temperature"] = temperature
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        t0 = time.monotonic()
        resp = await self._client.chat.completions.create(**kwargs)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        # Record token usage on the active accumulator (no-op when unbound,
        # which is what tests / one-off scripts get).
        acc = _usage_ctx.get()
        if acc is not None:
            acc.add(getattr(resp, "usage", None), elapsed_ms, stage=_stage_ctx.get())
        return resp.choices[0].message.content or ""

    async def chat_stream(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        model: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """Stream just the answer ``content`` deltas.

        Reasoning tokens (if any) are silently dropped — callers that want
        to display the chain of thought should use
        ``chat_stream_with_reasoning`` instead.
        """
        async for kind, piece in self.chat_stream_with_reasoning(
            system, user, temperature=temperature, max_tokens=max_tokens, model=model
        ):
            if kind == "content":
                yield piece

    async def chat_stream_with_reasoning(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        model: Optional[str] = None,
    ) -> AsyncIterator[Tuple[StreamKind, str]]:
        """Stream both the chain-of-thought and the final answer.

        Yields ``("reasoning", text)`` for every ``reasoning_content`` delta
        (only the reasoner model emits these) and ``("content", text)`` for
        every regular content delta. Non-reasoner models simply never emit
        the first kind, so callers can keep a single uniform loop.
        """
        chosen_model = model or self._model
        kwargs: dict[str, Any] = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": True,
        }
        if not _is_reasoner(chosen_model):
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        stream = await self._client.chat.completions.create(**kwargs)
        async for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            # ``reasoning_content`` is a DeepSeek extension; the OpenAI SDK
            # keeps unknown fields via Pydantic ``extra="allow"``, so a
            # plain attribute access works, but we still defensively use
            # getattr in case a future SDK release tightens the schema.
            r_piece = getattr(delta, "reasoning_content", None)
            if r_piece:
                yield ("reasoning", r_piece)
            c_piece = getattr(delta, "content", None)
            if c_piece:
                yield ("content", c_piece)

    async def chat_json(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
    ) -> Any:
        """Chat with JSON mode and tolerant parsing.

        Adds an application-level retry loop on top of the OpenAI SDK's
        network retries: if the model returns text that cannot be parsed as
        JSON, we re-issue the request a couple of times with a slightly
        nudged temperature.
        """
        last_exc: Optional[Exception] = None
        for attempt in range(JSON_RETRY_ATTEMPTS + 1):
            # Bump temperature very slightly per attempt to break out of
            # any deterministic failure mode the model fell into.
            t = min(1.0, temperature + 0.1 * attempt)
            try:
                raw = await self.chat(
                    system, user, json_mode=True, temperature=t, max_tokens=max_tokens
                )
                return parse_json(raw)
            except (json.JSONDecodeError, ValueError) as exc:
                last_exc = exc
                logger.warning(
                    "chat_json parse failure (attempt %d/%d): %s",
                    attempt + 1,
                    JSON_RETRY_ATTEMPTS + 1,
                    exc,
                )
                # short randomized backoff before next attempt
                await asyncio.sleep(0.5 + random.random())
            except (APITimeoutError, APIConnectionError, RateLimitError) as exc:
                # Network-level retries inside the SDK already exhausted —
                # propagate so the caller can mark the stage as failed.
                logger.error("chat_json network failure: %s", exc)
                raise
        # All JSON-parse retries exhausted: surface the underlying error.
        assert last_exc is not None
        raise last_exc


_singleton: LLM | None = None


def get_llm() -> LLM:
    global _singleton
    if _singleton is None:
        _singleton = LLM()
    return _singleton


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def parse_json(text: str) -> Any:
    """Decode possibly-fenced JSON; fall back to first ``{...}`` substring."""
    cleaned = _strip_code_fence(text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if match:
            return json.loads(match.group(0))
        raise
