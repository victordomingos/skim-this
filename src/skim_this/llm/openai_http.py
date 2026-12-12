"""OpenAI-compatible provider via httpx (no SDK).

Maps HTTP/auth/timeout failures to LlmError.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import httpx

from skim_this.llm.base import Llm, LlmConfig, LlmError, LlmUsage, Cancelled
from skim_this.llm.repetition import RepetitionGuard, trim_repetition
from skim_this.llm.retries import RetryPolicy, call_with_retry

_log = logging.getLogger("skim_this.llm.openai_http")


class OpenAiCompatibleLlm:
    """POST to any OpenAI-compatible /chat/completions endpoint.

    Supports streaming: *on_token* is called with each token as it arrives.
    """

    def __init__(
        self,
        config: LlmConfig,
        on_token: Callable[[str], None] | None = None,
    ) -> None:  # noqa: PLR0913
        self._config = config
        self._on_token = on_token
        # Transient failures (busy server, timeout, 429/5xx) are retried
        # with backoff; the per-attempt timeout grows so a long prefill
        # gets waited out (user, 2026-12-07).
        self._policy = RetryPolicy(attempts=config.retries + 1)

    # ── Usage extraction helper ──────────────────────────────────────

    @staticmethod
    def _extract_usage(resp: httpx.Response) -> LlmUsage:
        """Extract usage/timing data from an API response."""
        data = resp.json()
        usage = data.get("usage", {})
        stats = data.get("stats", {})
        choices = data.get("choices") or []
        finish_reason = (
            choices[0].get("finish_reason") if choices else None
        )

        return LlmUsage(
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            reasoning_tokens=usage.get(
                "completion_tokens_details", {}
            ).get("reasoning_tokens", 0),
            draft_model=stats.get("draft_model", ""),
            accepted_draft_tokens=stats.get(
                "accepted_draft_tokens_count", 0
            ),
            total_draft_tokens=stats.get("total_draft_tokens_count", 0),
            # Server-side timing (nanoseconds — reported by the API).
            prompt_token_time=usage.get("prompt_token_time", 0.0),
            total_token_time=usage.get("total_token_time", 0.0),
            total_time=usage.get("total_time", 0.0),
            request_count=1,
            truncated=finish_reason == "length",
        )

    # ── Error handling ───────────────────────────────────────────────

    @staticmethod
    def _error_detail(resp: httpx.Response) -> str:
        """Best-effort human-readable error from a failed response.

        Prefers the server's own ``error.message`` (OpenAI, LM Studio
        and Ollama all use this shape); falls back to the raw body.
        Returns ``""`` when nothing useful is available.
        """
        try:
            if not resp.is_closed:
                resp.read()
        except Exception:
            pass
        try:
            body = resp.text
        except Exception:
            body = ""
        if not body:
            return ""
        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str) and err:
                return err
            if data.get("message"):
                return str(data["message"])
        return " ".join(body.split())[:300]

    @classmethod
    def _http_error(cls, resp: httpx.Response) -> LlmError:
        """Build an LlmError that surfaces the server's own diagnosis.

        httpx's ``raise_for_status`` yields opaque messages like
        "Client error '400 Bad Request' for url ..." that hide what
        the server actually said (e.g. LM Studio: "No models loaded").
        """
        detail = cls._error_detail(resp)
        msg = f"server returned HTTP {resp.status_code}"
        if detail:
            msg += f": {detail}"
        err = LlmError(msg)
        # The status rides on the error so the retry policy can tell a
        # transient 429/5xx from the server's own 4xx diagnosis
        # (skim_this.llm.retries.is_retryable reads it).
        err.status = resp.status_code  # type: ignore[attr-defined]
        return err

    @staticmethod
    def _network_error(
        exc: BaseException, url: str, timeout: float,
    ) -> LlmError | None:
        """Map an httpx network failure to ``LlmError`` (``None`` if not one)."""
        if isinstance(exc, httpx.TimeoutException):
            return LlmError(f"request timed out after {timeout:.0f} s")
        if isinstance(exc, httpx.ConnectError):
            return LlmError(f"could not connect to {url}")
        if isinstance(exc, httpx.TransportError):
            return LlmError(
                f"connection to {url} failed ({type(exc).__name__})"
            )
        return None

    # ── Model context length (server-provided) ───────────────────────

    def context_length(self) -> int | None:
        """Return the context length, or ``None``.

        When the session was created through a provider, the provider
        can supply the context length via ``context_length(model)``.
        A session created directly, without a provider, returns
        ``None`` and sends no request.
        """
        provider = getattr(self, "_provider", None)
        if provider is None:
            return None
        return provider.context_length(self._config.model)

    # ── Main API method (returns only text) ──────────────────────────

    def complete(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        """Send a chat-completions request.

        Delegates to ``complete_with_usage`` so streaming and
        non-streaming paths behave identically.
        """
        return self.complete_with_usage(
            system, prompt, on_token=on_token
        )[0]

    # ── Streaming + usage variant ────────────────────────────────────

    def complete_with_usage(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
        request_start_time: float = 0.0,
        max_tokens: int | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[str, LlmUsage]:
        """Send a request and return ``(text, LlmUsage)``.

        *max_tokens* overrides the reply limit for this request only
        (``LlmConfig.max_tokens`` is the default); it is sent to the
        server as ``max_completion_tokens``, as is
        ``LlmConfig.reasoning_effort`` when set.

        When *on_token* is provided, a streaming attempt is made
        and tokens are delivered to the callback as they arrive.  If
        the server provides no tokens (some LM Studio reasoning
        models close the SSE stream after reasoning_content only),
        the full response is fetched via a non-streaming fallback.

        When *request_start_time* is provided (``time.monotonic()``),
        the client-side time-to-first-token (TTFT) is computed from
        the wall-clock interval between sending the request and
        receiving the first token.
        """
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        _log.info("llm request start: model=%s base=%s timeout=%ss",
                  self._config.model, self._config.base_url, self._config.timeout)

        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "max_completion_tokens": (
                max_tokens
                if max_tokens is not None
                else self._config.max_tokens
            ),
        }
        if self._config.reasoning_effort is not None:
            payload["reasoning_effort"] = self._config.reasoning_effort

        cb = on_token or self._on_token

        if cb:
            return self._try_stream_then_fallback(
                self._config.base_url,
                self._config.api_key,
                self._config.model,
                payload,
                cb,
                request_start_time=request_start_time
                if request_start_time
                else time.monotonic(),
                timeout=self._config.timeout,
                cancel=cancel,
                policy=self._policy,
            )

        # Non-streaming path — returns (text, usage).  Network failures
        # stay raw httpx exceptions inside the operation so the retry
        # policy can classify them; they are mapped to LlmError once the
        # retries run out.
        def _op(timeout: float) -> tuple[str, LlmUsage]:
            with httpx.Client(
                base_url=self._config.base_url,
                timeout=timeout,
            ) as client:
                resp = client.post(
                    "/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._config.api_key}"},
                )
                if resp.status_code >= 400:
                    raise OpenAiCompatibleLlm._http_error(resp)
                message = resp.json()["choices"][0]["message"]
                # Return only ``content`` (the final answer), discarding
                # ``reasoning_content`` (chain-of-thought monologue).
                text = message.get("content", "") or message.get(
                    "reasoning_content", ""
                )
                trimmed, repeating = trim_repetition(text)
                usage = self._extract_usage(resp)
                usage.repeating = repeating
                return trimmed, usage

        return self._with_retries(_op, cancel=cancel)

    # ── Chat (message-list) API ──────────────────────────────────────

    def complete_chat(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        """Send a chat-completions request with an explicit message list.

        Mirrors the OpenAI ``messages`` payload shape: each dict has
        ``"role"`` (``"system"``, ``"user"``, ``"assistant"``) and
        ``"content"`` (the text).  Streaming and non-streaming behave
        identically to ``complete()``.
        """
        return self._complete_chat_with_usage(
            messages, on_token=on_token
        )[0]

    def _complete_chat_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None = None,
        request_start_time: float = 0.0,
        max_tokens: int | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[str, LlmUsage]:
        """Send a request with an explicit *messages* list and return
        ``(text, LlmUsage)``.

        *max_tokens* overrides the reply limit for this request only;
        ``LlmConfig.reasoning_effort`` is sent when set.  Streaming and
        non-streaming paths behave identically to ``complete_with_usage``.
        """
        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "max_completion_tokens": (
                max_tokens
                if max_tokens is not None
                else self._config.max_tokens
            ),
        }
        if self._config.reasoning_effort is not None:
            payload["reasoning_effort"] = self._config.reasoning_effort

        cb = on_token or self._on_token

        if cb:
            return self._try_stream_then_fallback(
                self._config.base_url,
                self._config.api_key,
                self._config.model,
                payload,
                cb,
                request_start_time=request_start_time
                if request_start_time
                else time.monotonic(),
                timeout=self._config.timeout,
                cancel=cancel,
                policy=self._policy,
            )

        # Non-streaming path.  Network failures stay raw httpx
        # exceptions inside the operation (see complete_with_usage).
        def _op(timeout: float) -> tuple[str, LlmUsage]:
            with httpx.Client(
                base_url=self._config.base_url,
                timeout=timeout,
            ) as client:
                resp = client.post(
                    "/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._config.api_key}"},
                )
                if resp.status_code >= 400:
                    raise OpenAiCompatibleLlm._http_error(resp)
                message = resp.json()["choices"][0]["message"]
                text = message.get("content", "") or message.get(
                    "reasoning_content", ""
                )
                trimmed, repeating = trim_repetition(text)
                usage = self._extract_usage(resp)
                usage.repeating = repeating
                return trimmed, usage

        return self._with_retries(_op, cancel=cancel)

    # ── Internal helpers ─────────────────────────────────────────────

    def _with_retries(
        self,
        operation: Callable[[float], Any],
        *,
        cancel: threading.Event | None = None,
    ) -> Any:
        """Run *operation* (which receives the per-attempt timeout) under
        the retry policy; network failures are mapped to ``LlmError`` once
        the retries run out (or when the failure is not retryable)."""
        try:
            return call_with_retry(
                operation,
                policy=self._policy,
                base_timeout=float(self._config.timeout),
                cancel=cancel,
            )
        except Exception as exc:
            err = OpenAiCompatibleLlm._network_error(
                exc,
                self._config.base_url,
                self._policy.timeout_for(
                    self._policy.attempts - 1, float(self._config.timeout)
                ),
            )
            if err is not None:
                raise err from exc
            raise

    @staticmethod
    def _fetch_text_and_stats(
        url: str,
        api_key: str,
        payload: dict[str, Any],
        cb: Callable[[str], None],
        first_token_time: float | None,
        request_start_time: float,
        timeout: float,
        policy: RetryPolicy | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[str, LlmUsage]:
        """Make a single non-streaming request, return (text, stats).

        Used when the streaming path produced no usable text
        (LM Studio reasoning models) or when the stream RAISED an
        exception.  Returns only ``content`` (the final answer),
        discarding ``reasoning_content`` (chain-of-thought).

        *policy* retries transient failures (timeouts, 429/5xx) with
        backoff; without one the request is made once, as before.
        """
        if policy is None:
            policy = RetryPolicy(attempts=1)
        base_timeout = float(timeout)

        def _op(attempt_timeout: float) -> tuple[str, LlmUsage]:
            with httpx.Client(
                base_url=url, timeout=attempt_timeout
            ) as client:
                resp = client.post(
                    "/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                if resp.status_code >= 400:
                    raise OpenAiCompatibleLlm._http_error(resp)
                body = resp.json()
                choices = body.get("choices")
                if not choices:
                    return ("", OpenAiCompatibleLlm._extract_usage(resp))
                # Return only ``content`` (the final answer), discarding
                # ``reasoning_content`` (chain-of-thought monologue).
                final_text = choices[0].get("message", {}).get("content")
                if not final_text:
                    final_text = choices[0].get("message", {}).get(
                        "reasoning_content"
                    )
                final_text, repeating = trim_repetition(final_text or "")
                cb(final_text)  # deliver the (trimmed) final text once
                final_usage = OpenAiCompatibleLlm._extract_usage(resp)
                final_usage.repeating = repeating
                if first_token_time is not None:
                    final_usage.ttft = (
                        first_token_time - request_start_time
                    )
                return final_text or "", final_usage

        try:
            return call_with_retry(
                _op, policy=policy, base_timeout=base_timeout, cancel=cancel,
            )
        except Exception as exc:
            err = OpenAiCompatibleLlm._network_error(exc, url, base_timeout)
            if err is not None:
                raise err from exc
            raise

    @staticmethod
    def _try_stream_then_fallback(
        url: str,
        api_key: str,
        model: str,
        payload: dict[str, Any],
        cb: Callable[[str], None],
        request_start_time: float,
        timeout: float = 120.0,
        cancel: threading.Event | None = None,
        policy: RetryPolicy | None = None,
    ) -> tuple[str, LlmUsage]:
        """Attempt streaming; fall back to non-streaming if needed.

        Tokens are delivered to *cb* **as they arrive** via streaming.
        If the SSE stream fails and no tokens were delivered yet, the
        full response is fetched via a non-streaming fallback.  If the
        stream already delivered some tokens, the failure is surfaced
        as ``LlmError`` (a partial stream is not useful to retry).

        The final SSE chunk is parsed for server-side timing when
        present (OpenAI-style).  LM Studio does not include those
        fields in SSE responses, so no extra request is made.

        *cancel*, when given, is checked on every stream line — not
        only on content tokens — so a run stopped while the model is
        still *thinking* (reasoning_content deltas, no ``cb`` calls
        yet) aborts at once instead of waiting for the first content
        token.  It is also checked before any non-streaming fallback
        request, so a cancelled run never starts a new one.

        TTFT (time-to-first-token) is computed client-side by timing
        the wall-clock interval between sending the request and
        delivering the very first token to *cb*.

        A repetition guard stops the stream as soon as the reply
        loops (the same block over and over): the text delivered so
        far is returned trimmed, with ``usage.repeating`` set, and no
        fallback request is made.
        """
        import json

        _first_token_time: float | None = None
        guard = RepetitionGuard()
        repeating = False

        # Wrap the callback to capture the wall-clock time of the
        # first token — gives a client-side proxy for prefill time.
        def _on_token_wrapped(token: str) -> None:
            nonlocal _first_token_time
            if token and _first_token_time is None:
                _first_token_time = time.monotonic()
            cb(token)

        # One streaming attempt, with the per-attempt *attempt_timeout*.
        # Network failures stay raw httpx exceptions so the retry
        # policy can classify them — but only while no token has been
        # delivered yet: once tokens reached *cb*, a retry would show
        # the text twice, so the failure becomes a final LlmError.
        # An LlmError (server rejection, partial stream) is never
        # retried.
        def _stream_once(attempt_timeout: float) -> tuple[str, LlmUsage]:
            import json

            streamed_local: list[str] = []
            finish_local: str | None = None
            guard = RepetitionGuard()
            nonlocal repeating

            with httpx.Client(
                base_url=url, timeout=attempt_timeout
            ) as client:
                with client.stream(
                    "POST",
                    "/chat/completions",
                    json={
                        **payload,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    },
                    headers={"Authorization": f"Bearer {api_key}"},
                ) as resp:
                    if resp.status_code >= 400:
                        # The server rejected the request outright
                        # (unknown model, nothing loaded, ...).  Read
                        # the body first so the error can carry the
                        # server's own diagnosis.  429/5xx carry the
                        # status and are retried; other 4xx fail fast.
                        try:
                            resp.read()
                        except Exception:
                            pass
                        raise OpenAiCompatibleLlm._http_error(resp)
                    last_chunk_data: dict[str, Any] | None = None
                    try:
                        for line in resp.iter_lines():
                            if cancel is not None and cancel.is_set():
                                raise Cancelled()
                            chunk = line.removeprefix("data: ").strip()
                            if not chunk:
                                continue
                            if chunk == "[DONE]":
                                break
                            try:
                                data = json.loads(chunk)
                                last_chunk_data = data
                            except json.JSONDecodeError:
                                continue
                            # fm serve sends `event: error` + error object
                            # after normal chunks.  Raise at once so there's
                            # no non-streaming retry.
                            if "error" in data:
                                err_obj = data["error"]
                                msg = (
                                    err_obj["message"]
                                    if isinstance(err_obj, dict) and "message" in err_obj
                                    else str(err_obj)
                                )
                                raise LlmError(msg)
                            choices = data.get("choices", [])
                            # Handle empty choices (final chunk with usage).
                            if not choices:
                                continue
                            choice = choices[0]
                            # The server sends a null ``finish_reason`` until
                            # the last chunk; keep the last non-null value.
                            fr = choice.get("finish_reason")
                            if fr is not None:
                                finish_local = fr
                            delta = choice.get("delta", {})
                            # Collect only *content* (the final answer).
                            # Filter out *reasoning_content* (chain-of-thought)
                            # to avoid leaking the model's internal monologue
                            # into the console output.  The token count is
                            # still captured via usage.stats for the footer.
                            token = delta.get("content", "")
                            if token:
                                streamed_local.append(token)
                                _on_token_wrapped(token)
                                if guard.feed(token):
                                    # The reply looped: stop reading the
                                    # stream at once; the with blocks below
                                    # are left normally.
                                    repeating = True
                                    break
                    except (Cancelled, LlmError):
                        raise
                    except Exception as exc:
                        if streamed_local:
                            # Tokens already reached *cb*: a retry would
                            # show the text twice.
                            detail = OpenAiCompatibleLlm._network_error(
                                exc, url, attempt_timeout
                            )
                            raise LlmError(
                                "stream interrupted after partial output"
                                + (f": {detail}" if detail else "")
                            ) from exc
                        raise  # raw httpx failure: retryable classification

            text = "".join(streamed_local)

            # ── Extract server-side stats from final SSE chunk ─
            usage = LlmUsage()
            if last_chunk_data and last_chunk_data.get("usage"):
                # OpenAI-style SSE: last chunk has full usage (incl. timing).
                usage = LlmUsage(
                    prompt_tokens=last_chunk_data["usage"].get(
                        "prompt_tokens", 0
                    ),
                    completion_tokens=last_chunk_data["usage"].get(
                        "completion_tokens", 0
                    ),
                    total_tokens=last_chunk_data["usage"].get(
                        "total_tokens", 0
                    ),
                    reasoning_tokens=last_chunk_data["usage"].get(
                        "completion_tokens_details", {}
                    ).get("reasoning_tokens", 0),
                    # Server-side timing (nanoseconds).
                    prompt_token_time=last_chunk_data["usage"].get(
                        "prompt_token_time", 0.0
                    ),
                    total_token_time=last_chunk_data["usage"].get(
                        "total_token_time", 0.0
                    ),
                    total_time=last_chunk_data["usage"].get(
                        "total_time", 0.0
                    ),
                )

            # TTFT (client-side): time from sending the request
            # to receiving the very first token.
            if _first_token_time is not None:
                usage.ttft = (
                    _first_token_time - request_start_time
                )

            if finish_local is not None:
                usage.truncated = finish_local == "length"

            # ── Decide whether to fall through to non-streaming ─
            if repeating:
                # The reply looped: return what was delivered,
                # trimmed to the first copy of the loop.  No
                # fallback request is made.
                usage.repeating = True
                return trim_repetition(text)[0], usage
            if not text:
                # No tokens delivered (streaming produced empty text,
                # e.g. reasoning-only models that send only
                # reasoning_content).  Fetch the real answer via
                # non-streaming — unless the run was cancelled while
                # the model was still thinking.
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                return OpenAiCompatibleLlm._fetch_text_and_stats(
                    url, api_key, payload, cb,
                    _first_token_time, request_start_time,
                    timeout=attempt_timeout,
                    policy=policy,
                    cancel=cancel,
                )

            # Text was delivered via streaming — do NOT retry.
            return text, usage

        try:
            if policy is None:
                text, usage = _stream_once(float(timeout))
            else:
                text, usage = call_with_retry(
                    _stream_once, policy=policy,
                    base_timeout=float(timeout), cancel=cancel,
                )
            return text, usage  # streaming succeeded — no fallback
        except Cancelled:
            raise
        except LlmError:
            raise  # server rejected the request — do not retry
        except Exception as exc:
            if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
                # The fallback would hit the same timeout / dead server.
                err = OpenAiCompatibleLlm._network_error(exc, url, timeout)
                assert err is not None
                raise err from exc
            # Stream broke before any token (closed early, protocol
            # error, malformed chunk): fall through to non-streaming.

        # ── Non-streaming fallback (stream raised before any token) ──
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        return OpenAiCompatibleLlm._fetch_text_and_stats(
            url, api_key, payload, cb,
            _first_token_time, request_start_time,
            timeout=timeout,
            policy=policy,
            cancel=cancel,
        )