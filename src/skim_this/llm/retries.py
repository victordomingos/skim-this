"""Retry with backoff for transient LLM server failures (user, 2026-12-07).

A server busy with other requests still answers — it just queues them.
A client that gives up at the first timeout loses a request the server
would have served.  :func:`call_with_retry` retries the transient
failures (timeouts, connection errors, 429/5xx) with exponential
backoff and jitter, and grows the per-attempt timeout so a long prefill
eventually gets through.

Retryability is decided by exception type (:func:`is_retryable`) and by
the HTTP status carried on the error (:func:`status_retryable`); the
client sets ``LlmError.status`` when it maps a failed response, so a
429/5xx is retried without parsing error messages.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

import httpx

from skim_this.llm.base import Cancelled, LlmError

_log = logging.getLogger("skim_this.llm.retries")

T = TypeVar("T")

#: HTTP statuses worth retrying: rate limits and server-side trouble.
#: 4xx other than 429 are the server's own diagnosis — fail fast.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def status_retryable(status: int | None) -> bool:
    """Whether an HTTP *status* is worth retrying (429/5xx)."""
    return status is not None and status in RETRYABLE_STATUSES


def is_retryable(exc: BaseException) -> bool:
    """Whether *exc* is a transient failure worth retrying.

    ``httpx`` timeouts, connection errors and protocol errors, plus an
    ``LlmError`` whose HTTP status is retryable (``LlmError.status``,
    set by the client when it maps a failed response).
    """
    if isinstance(exc, LlmError):
        return status_retryable(getattr(exc, "status", None))
    return isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.ReadError,
        ),
    )


@dataclass(frozen=True)
class RetryPolicy:
    """How many attempts, how long to wait, how the timeout grows.

    ``attempts`` counts the first try too (``attempts=4`` = 1 + 3
    retries).  The per-attempt timeout grows ``timeout_growth`` per
    attempt, capped at ``max_timeout``: a server busy prefilling another
    request gets waited out instead of dropped.
    """

    attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.25
    timeout_growth: float = 2.0
    max_timeout: float = 600.0

    def delay(self, attempt: int) -> float:
        """Backoff before retry *attempt* (0-based): exponential + jitter."""
        raw = self.base_delay * (2.0 ** attempt)
        capped = min(raw, self.max_delay)
        if self.jitter <= 0.0:
            return capped
        spread = capped * self.jitter
        return capped + random.uniform(-spread, spread)

    def timeout_for(self, attempt: int, base: float) -> float:
        """Per-attempt timeout: *base* grown ``timeout_growth`` per attempt."""
        if attempt <= 0:
            return float(base)
        return min(
            float(base) * (self.timeout_growth ** attempt), self.max_timeout
        )


def call_with_retry(
    operation: Callable[[float], T],
    *,
    policy: RetryPolicy,
    base_timeout: float,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Run *operation* (which receives the per-attempt timeout, in
    seconds) until it succeeds or the retries run out.

    Retries only what :func:`is_retryable` accepts; ``Cancelled`` and
    any other exception propagate at once, and a set *cancel* stops the
    loop before the next attempt.  Every retry is logged.

    *sleep* defaults to :func:`time.sleep`, resolved at call time so
    tests can patch it out (a bound default would defeat that).
    """
    if sleep is None:
        sleep = time.sleep
    attempt = 0
    while True:
        timeout = policy.timeout_for(attempt, base_timeout)
        try:
            return operation(timeout)
        except BaseException as exc:  # noqa: BLE001 — classified below
            if isinstance(exc, Cancelled) or not is_retryable(exc):
                raise
            if cancel is not None and cancel.is_set():
                raise
            if attempt + 1 >= policy.attempts:
                _log.warning(
                    "llm request gave up after %d attempts: %s",
                    policy.attempts, exc,
                )
                raise
            delay = policy.delay(attempt)
            _log.warning(
                "llm request attempt %d/%d failed (%s); retrying in %.1f s "
                "with a %.0f s timeout",
                attempt + 1, policy.attempts, exc, delay,
                policy.timeout_for(attempt + 1, base_timeout),
            )
            sleep(delay)
            attempt += 1
