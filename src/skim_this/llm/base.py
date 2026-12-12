"""LLM protocol and configuration.

The abstraction is one method: ``complete(system, prompt)`` → str.
When a streaming callback is provided, tokens arrive incrementally.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol


class Cancelled(Exception):
    """The caller cancelled the run via ``cancel`` (a ``threading.Event``).

    A cancel is **not** a model failure: callers must be able to tell it
    from ``LlmError`` and handle the two separately.
    """


class LlmError(Exception):
    """Raised when an LLM request fails."""


class NotSupportedError(LlmError):
    """Raised when a provider cannot perform an operation."""


class Llm(Protocol):
    """Minimal LLM interface: two strings in, one string out."""

    def complete(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str: ...


@dataclass
class LlmUsage:
    """Usage statistics from an LLM response."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int = 0
    draft_model: str = ""
    accepted_draft_tokens: int = 0
    total_draft_tokens: int = 0

    # Server-side timing (nanoseconds) — reported by the API in the
    # response.  When the server does not provide these values (e.g.
    # LM Studio), they remain 0.
    prompt_token_time: float = 0.0    # server prefill (ns)
    total_token_time: float = 0.0     # server decode (ns)
    total_time: float = 0.0           # server total = prefill + decode (ns)

    # Client-side: time between sending the request and receiving
    # the very first token  (seconds).  Computed from the streaming
    # layer.  Available regardless of what the server reports.
    ttft: float = 0.0                 # time-to-first-token (s)

    # Number of HTTP requests made for this response (1 = single call,
    # 2 = separate summary + keypoints, 3+ = combined fallback).
    request_count: int = 1

    # The server said the reply stopped at the reply limit
    # (``finish_reason == "length"``): the answer may be cut off
    # (e.g. a reasoning model that spent the whole budget thinking).
    truncated: bool = False

    # The reply fell into a loop (the same block repeated ``TIMES``
    # times in a row): the client trimmed it and, for a stream,
    # stopped reading (``repetition.RepetitionGuard``).
    repeating: bool = False

    @property
    def text_tokens(self) -> int:
        """Completion tokens minus those spent on reasoning."""
        return max(0, self.completion_tokens - self.reasoning_tokens)

    @property
    def decode_tokens(self) -> int:
        """Tokens spent on the actual answer (excluding reasoning + drafts)."""
        return max(0, self.total_tokens - self.prompt_tokens)

    @property
    def has_reasoning(self) -> bool:
        return self.reasoning_tokens > 0


def is_context_error(exc: BaseException) -> bool:
    """True when the server says the request did not fit the model's context.

    Matches ``LlmError`` whose message contains "context size", "context
    length" or "context window" (case-insensitive).  Non-``LlmError``
    exceptions always return ``False``.
    """
    if not isinstance(exc, LlmError):
        return False
    lower = str(exc).lower()
    return (
        "context size" in lower
        or "context length" in lower
        or "context window" in lower
    )


@dataclass
class LlmConfig:
    """Configuration for an LLM provider.

    ``max_tokens`` is the reply limit (in tokens) sent with every
    request.  ``reasoning_effort``, when set, is sent as the
    ``reasoning_effort`` field of every request: ``"none"`` turns
    reasoning off on LM Studio for the models that reason.
    ``retries`` is the number of retries after the first attempt for
    transient failures (timeouts, connection errors, 429/5xx) — see
    :mod:`skim_this.llm.retries`.
    """

    provider: str
    model: str
    base_url: str
    api_key: str = "no-key"
    timeout: int = 120
    max_tokens: int = 4096
    reasoning_effort: str | None = None
    retries: int = 3
