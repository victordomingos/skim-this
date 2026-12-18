"""LLM package: factory, presets, summarize, keypoints.

`summarize` and `keypoints` live here above the protocol so they are
provider-agnostic and reused for any future provider.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Sequence

from skim_this.llm.auto_load import ensure_model_loaded
from skim_this.llm.base import Llm, LlmConfig, LlmError, LlmUsage, Cancelled
from skim_this.llm.openai_http import OpenAiCompatibleLlm
from skim_this.llm.providers import get_provider
from skim_this.llm.selection import (
    NoModelError,
    candidate_models,
    resolve_model,
    score_model,
    select_text_model,
)
from skim_this.models import Content

from skim_this.tasks import combined as _combined_task
from skim_this.tasks import analysis as _analysis_task
from skim_this.tasks import keypoints as _keypoints_task
from skim_this.tasks import notes as _notes_task
from skim_this.tasks import chapters as _chapters_task
from skim_this.tasks import detect as _detect_task
from skim_this.tasks import questions as _questions_task
from skim_this.tasks import summary as _summary_task
from skim_this.tasks import title as _title_task
from skim_this.tasks import system_prompt
from skim_this.tasks.replies import salvage_json_object

DEFAULT_MAX_TOKENS = 4096
THINK_MAX_TOKENS = 16384

_log = logging.getLogger("skim_this.llm")


class _EffortFallback:
    """Transparent wrapper: when the server rejects the request because of
    the ``reasoning_effort`` option (HTTP 400), drop the option from the
    config and retry the request once without it.

    LM Studio's Splash speculative-decoding engine, for example, rejects
    ``reasoning_effort: "none"`` — the value skim sends when answering
    without reasoning — while accepting ``minimal``/``low``/``medium``/
    ``high`` (and its model registry advertises yet another set).  The
    option is a per-request nicety: without it the server uses its own
    default, so a rejected value must degrade the answer, not fail the
    request.
    """

    _REQUEST_METHODS = frozenset(
        {"complete", "complete_with_usage", "complete_chat"}
    )

    def __init__(self, inner: object) -> None:
        self._inner = inner
        self._config: LlmConfig | None = getattr(inner, "_config", None)

    def __getattr__(self, name: str) -> object:
        # Everything else (``_config``, ``context_length``, ``close``, …)
        # is forwarded as it is; the request methods get the fallback.
        attr = getattr(self._inner, name)
        if name in self._REQUEST_METHODS and callable(attr):
            def _call(*args: object, **kwargs: object) -> object:
                return self._with_effort_fallback(attr, *args, **kwargs)
            return _call
        return attr

    def _with_effort_fallback(
        self, fn: Callable[..., Any], *args: object, **kwargs: object,
    ) -> Any:
        config = self._config
        if config is None or config.reasoning_effort is None:
            return fn(*args, **kwargs)
        try:
            return fn(*args, **kwargs)
        except LlmError as exc:
            if not self._is_rejection(exc):
                raise
            _log.warning(
                "server rejected reasoning_effort=%r (%s); "
                "retrying without it",
                config.reasoning_effort, exc,
            )
            config.reasoning_effort = None
            return fn(*args, **kwargs)

    @staticmethod
    def _is_rejection(exc: LlmError) -> bool:
        """Whether *exc* is the server rejecting the ``reasoning_effort``
        option: a 400 (the client carries the status) or an error that
        names the option."""
        if getattr(exc, "status", None) == 400:
            return True
        return "reasoning_effort" in str(exc).lower()


def session_options(
    *,
    think: bool,
    max_tokens: int | None,
    can_toggle: bool,
) -> dict[str, object]:
    """The keyword arguments for ``open``, holding only what differs from
    the defaults.

    (Providers whose ``open`` takes only the model keep working: with
    the defaults and a provider that cannot toggle reasoning, the dict
    is empty.)

    * ``max_tokens`` — the limit (*max_tokens* when given, else
      ``THINK_MAX_TOKENS`` with *think*, else ``DEFAULT_MAX_TOKENS``),
      only when it is not ``DEFAULT_MAX_TOKENS``;
    * ``reasoning_effort="none"`` — when not *think* and *can_toggle*
      (the model can run with reasoning off).
    """
    limit = (
        max_tokens
        if max_tokens is not None
        else THINK_MAX_TOKENS if think else DEFAULT_MAX_TOKENS
    )
    options: dict[str, object] = {}
    if limit != DEFAULT_MAX_TOKENS:
        options["max_tokens"] = limit
    if not think and can_toggle:
        options["reasoning_effort"] = "none"
    return options


def make_llm(
    provider: str,
    model: str | None,
    api_base: str | None,
    api_key: str,
    timeout: int = 120,
    *,
    think: bool = False,
    max_tokens: int | None = None,
    cancel: threading.Event | None = None,
) -> Llm:
    """Factory: returns an Llm implementation for *provider*.

    When *model* is None and the provider is a preset (lmstudio,
    ollama, openai), this attempts to auto-detect the server's
    available models and picks a suitable text model.

    *think* lets the model reason (default ``False`` — answers without
    reasoning are the default).  When it is ``False``, the provider's
    ``reasoning_toggle`` is asked (and ``"none"`` is sent when the
    model can be turned off); when it is ``True``, the reply limit
    defaults to ``THINK_MAX_TOKENS`` (reasoning needs room).  With the
    defaults and a provider that cannot toggle, ``open`` gets the model
    only, as before.
    """
    prov = get_provider(
        provider,
        base_url=api_base,
        api_key=api_key,
        timeout=timeout,
    )

    resolved = resolve_model(prov, model, timeout=timeout)

    # Providers that can load models make sure the model is actually in
    # memory before the first request (LM Studio's load endpoint returns
    # as soon as the load is accepted, not when it is done).  When the
    # server cannot say what is loaded, this keeps the old fire-and-
    # forget behaviour.  *cancel* — the job's Stop event — reaches the
    # wait loops, so pressing Stop ends the job during the load instead
    # of after it (user, 2026-12-10).  Then open the *resolved* model.
    if prov.capabilities.can_load_models:
        ensure_model_loaded(prov, resolved, cancel=cancel)

    can_toggle = False if think else prov.reasoning_toggle(resolved)
    options = session_options(
        think=think, max_tokens=max_tokens, can_toggle=can_toggle,
    )
    client = prov.open(resolved, **options)  # type: ignore[no-any-return]
    if options.get("reasoning_effort") is not None:
        # The server may reject the ``reasoning_effort`` option (LM
        # Studio's Splash engine rejects ``"none"``): the wrapper drops
        # it and retries the request without it.
        client = _EffortFallback(client)
    return client

# ── High-level helpers (with usage tracking) ----------------------------------

from skim_this.llm.budget import fit_transcript


def _no_token(token: str) -> None:
    """Swallow a token: the request streams inside, but the reply is never shown.

    Every request gets a token callback (30d): the hidden helpers (notes,
    condense, chapters, detection, analysis) pass this no-op, so the client's
    stream — and with it the repetition guard and the timeout between pieces
    — applies to them, while nothing of the reply reaches ``on_llm_token``.
    """


def _wrap_token(
    on_token: Callable[[str], None] | None,
    cancel: threading.Event | None,
) -> Callable[[str], None] | None:
    """Return a callback wrapper that raises ``Cancelled`` when *cancel* is set.

    When *cancel* is ``None``, return *on_token* unchanged (without a cancel
    there is no wrapping).
    """
    if cancel is None:
        return on_token

    def _wrapper(token: str) -> None:
        if cancel.is_set():
            raise Cancelled()
        if on_token is not None:
            on_token(token)

    return _wrapper


def _complete_for(llm: Llm):
    """The ``complete_with_usage`` / ``complete`` choice shared by the
    task helpers below.

    A plain ``complete`` session has no usage and no streaming, so the
    ``cancel`` kwarg (a streaming-client concern) is dropped for it.
    """
    complete_fn = getattr(llm, "complete_with_usage", None)
    if callable(complete_fn):
        return complete_fn

    def _call(system: str, prompt: str, **kw: Any) -> tuple[str, LlmUsage]:
        kw.pop("cancel", None)
        return llm.complete(system, prompt, **kw), LlmUsage()

    return _call


def _cancel_kw(cancel: threading.Event | None) -> dict[str, Any]:
    """The ``cancel`` kwarg for session calls — only passed while a cancel
    is in play, so sessions without the parameter (older engines, plain
    ``complete``-only fakes) keep working unchanged."""
    return {"cancel": cancel} if cancel is not None else {}


def _fallback_prompt(question: str, previous: Sequence[tuple[str, str]]) -> str:
    """Build a flat two-string prompt for LLMs without ``complete_chat``.

    *previous* is a sequence of ``(question, answer)`` pairs.  Returns a
    string in the format::

        Question 1: <q1>
        Answer 1: <a1>

        Question 2: <q2>
        Answer 2: <a2>

        Question N: <new question>

    Numbering restarts at 1 for each call.  This is THE fallback format;
    task 08's prefix-stability proof depends on it being deterministic
    (not byte-identical to a particular draft, just consistent).
    """
    parts: list[str] = []
    for i, (q, a) in enumerate(previous, start=1):
        parts.append(f"Question {i}: {q}\nAnswer {i}: {a}")
    parts.append(f"Question {len(previous) + 1}: {question}")
    return "\n\n".join(parts)


def _summarize_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    size: str = "l",
    *,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (summary_string, LlmUsage).

    Uses ``complete_with_usage`` when available, otherwise falls back
    to ``complete`` and returns a zeroed ``LlmUsage``.
    """
    on_start("Summary")

    transcript = fit_transcript(transcript_text, budget)

    full_prompt = _summary_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript,
        size=size,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Summary", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Start timing the request (client-side TTFT). ───────
    import time
    request_start_time = time.monotonic()

    # Try to use the extended API (OpenAI-compatible providers).
    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(on_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def summarize(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
) -> str:
    """Return a summary string (single call or map-reduce)."""
    result, _ = _summarize_with_usage(
        llm, content, transcript_text, language, on_start, on_token,
    )
    return result


def _keypoints_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str | None,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    size: str = "l",
    *,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[str], LlmUsage]:
    """Return (bullet_list, LlmUsage)."""

    text = transcript_text if transcript_text else "(no transcript available)"
    transcript = fit_transcript(text, budget)

    full_prompt = _keypoints_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript,
        size=size,
    )

    on_start("Key points")

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Key points", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Start timing the request (client-side TTFT). ───────
    import time
    request_start_time = time.monotonic()

    call = _complete_for(llm)

    result_text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(on_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )

    return _keypoints_task.parse(result_text), usage


def keypoints(
    llm: Llm,
    content: Content,
    transcript_text: str | None,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    size: str = "l",
) -> list[str]:
    """Return a list of bullet-point strings."""
    result, _ = _keypoints_with_usage(
        llm, content, transcript_text, language, on_start, on_token, size,
    )
    return result


# ── Combined (single-call) helpers ------------------------------------------------


def combined(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    size: str = "l",
    *,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    on_debug: Callable[[str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    cancel: threading.Event | None = None,
) -> tuple[str, list[str]]:
    """Return (summary, keypoints) from a single LLM call.

    Sends ONE prompt that requests both summary and key points in
    a structured JSON response.  If the JSON parsing fails, falls
    back to the standard 2-call approach (summary + keypoints
    separately).

    Returns ``(summary_string, keypoints_list)``.
    """
    on_start("Summary + Key points")

    transcript = fit_transcript(transcript_text, budget)

    full_prompt = _combined_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript,
        size=size,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Combined", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Timing (TTFT). ─────────────────────────────────────────
    import time

    request_start_time = time.monotonic()

    # Try to use the extended API (OpenAI-compatible providers).
    call = _complete_for(llm)

    text, _usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(on_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )

    # Try JSON parsing first.
    try:
        parsed = _combined_task.parse(text)
    except Exception:
        parsed = None  # unexpected error → fall back to 2 separate calls
    if parsed:
        return parsed[0], parsed[1]  # (summary, keypoints_list)

    # Fallback: if JSON parsing fails, try the 2 separate calls.
    summary_text = _summarize_with_usage(
        llm, content, transcript, language,
        on_start=lambda _: on_start("Summary"), on_token=on_token, size=size,
        budget=budget,
        on_prompt=on_prompt,
        cancel=cancel,
    )[0]

    keypoints_list = _keypoints_with_usage(
        llm, content, transcript, language,
        on_start=lambda _: on_start("Key points"), on_token=on_token, size=size,
        budget=budget,
        on_prompt=on_prompt,
        cancel=cancel,
    )[0]

    on_debug("Combined call returned unparseable JSON; fell back to 2 separate calls.")

    return summary_text, keypoints_list


def _answer_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    question: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    question_num: int = 1,
    cancel: threading.Event | None = None,
    facts: list[str] | None = None,
    previous: Sequence[tuple[str, str]] = (),
    digest: str | None = None,
) -> tuple[str, LlmUsage]:
    """Answer a single question via the LLM (with usage tracking).

    Uses ``complete_with_usage`` when available, otherwise falls back
    to ``complete`` and returns a zeroed ``LlmUsage``.  The ``on_start``
    callback receives ``"Q{n}"`` where ``n`` is the question number
    (defaults to 1).

    *facts* (2026-12-11) are computed figures for the prompt (e.g. the
    overall speaking pace the report's chart shows).

    *previous* (2026-12-12) are earlier ``(question, answer)`` turns,
    most recent last, rendered into the prompt so a follow-up keeps the
    conversation's context.  The caller bounds them to the model context
    (:func:`skim_this.llm.budget.fit_chat_history`).

    *digest* (2026-12-12, Área 33 Fase D) is the internal rolling summary
    of the turns that no longer fit — rendered as "earlier conversation".

    Returns ``(answer_string, LlmUsage)``.
    """
    on_start(f"Q{question_num}")

    transcript = fit_transcript(transcript_text, budget)

    full_prompt = _questions_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript,
        question=question,
        facts=facts,
        previous=previous,
        digest=digest,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Question", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Timing (TTFT). ───────────────────────────────────────
    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(on_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def _notes_with_usage(
    llm: Llm,
    content: Content,
    part: str,
    index: int,
    total: int,
    language: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (notes_string, LlmUsage) for one part of a long transcript.

    Uses ``complete_with_usage`` when available, otherwise falls back
    to ``complete`` and returns a zeroed ``LlmUsage``.  The notes are
    streamed inside, never shown: the token callback is the no-op
    :func:`_no_token`, wrapped with *cancel* so the reply still stops when
    the run is cancelled.
    """
    on_start(f"Part {index}/{total}")

    full_prompt = _notes_task.build_prompt(
        title=content.title,
        description=content.description,
        part=part,
        index=index,
        total=total,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Notes", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def _chapters_with_usage(
    llm: Llm,
    content: Content,
    blocks: list[str],
    language: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (reply_string, LlmUsage) for one group of chapter blocks.

    Uses ``complete_with_usage`` when available, otherwise falls back
    to ``complete`` and returns a zeroed ``LlmUsage``.  The reply is JSON
    and is streamed inside, never shown: the token callback is the no-op
    :func:`_no_token`, wrapped with *cancel* so the reply still stops when
    the run is cancelled.  The reply is returned raw; the caller parses it.
    """
    on_start("Chapters")

    full_prompt = _chapters_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        blocks=blocks,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Chapters", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def _chapter_with_usage(
    llm: Llm,
    content: Content,
    block: str,
    language: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (reply_string, LlmUsage) for the plain-text request of one chapter.

    Built the same way as :func:`_chapters_with_usage`: the prompt is
    ``_chapters_task.build_single_prompt`` with the video title and the
    chapter *block*, the system prompt is the output language, and the reply
    is plain text, streamed inside, never shown: the token callback is the
    no-op :func:`_no_token`, wrapped with *cancel*.  The reply is returned
    raw; the caller parses it with ``_chapters_task.parse_single``.
    """
    on_start("Chapters")

    full_prompt = _chapters_task.build_single_prompt(
        language=language,
        title=content.title,
        block=block,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Chapter", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def _detect_with_usage(
    llm: Llm,
    content: Content,
    text: str,
    index: int,
    total: int,
    language: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (reply_string, LlmUsage) for one section-detection request.

    The counterpart of :func:`_chapters_with_usage` for a video without
    YouTube chapters: *text* is part *index* of *total* of the transcript
    with sparse time marks, and the model is asked to detect the sections
    in it (``tasks.detect.build_prompt``).  The reply is JSON and is
    streamed inside, never shown: the token callback is the no-op
    :func:`_no_token`, wrapped with *cancel* so the reply still stops when
    the run is cancelled.  The reply is returned raw; the caller parses it
    with ``tasks.detect.parse``.
    """
    on_start("Sections")

    full_prompt = _detect_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        text=text,
        index=index,
        total=total,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Sections", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    reply, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return reply, usage


def _translate_title_with_usage(
    llm: Llm,
    title: str,
    language: str,
    *,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (translated_title, LlmUsage) for a title-translation request.

    The prompt asks the model for the title translated into *language*
    (``tasks.title.build_prompt``); the reply is parsed with
    ``tasks.title.parse``.  Deliberately silent: no stage events, no
    token callback, no prompt callback — the golden ``llm_calls`` lists
    and prompt labels must not move.
    """
    full_prompt = _title_task.build_prompt(title=title, language=language)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    reply, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return reply, usage


def _condense_with_usage(
    llm: Llm,
    content: Content,
    notes: str,
    index: int,
    total: int,
    language: str,
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Return (condensed_text, LlmUsage) for one group of joined notes.

    Uses ``complete_with_usage`` when available, otherwise falls back
    to ``complete`` and returns a zeroed ``LlmUsage``.  The condense is
    streamed inside, never shown: the token callback is the no-op
    :func:`_no_token`, wrapped with *cancel* so the reply still stops when
    the run is cancelled.
    """
    on_start(f"Notes {index}/{total}")

    full_prompt = _notes_task.build_condense_prompt(
        title=content.title,
        notes=notes,
        index=index,
        total=total,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Condense", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    return text, usage


def _combined_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    size: str = "l",
    *,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    on_debug: Callable[[str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    cancel: threading.Event | None = None,
) -> tuple[str, list[str], str, LlmUsage]:
    """Return (summary, keypoints, title, usage) from a combined call.

    Like ``combined()`` but also returns the ``LlmUsage`` object,
    including ``request_count`` (1 = single call, 3 = fallback).
    The third element is a translated title from the output language
    (empty string when the prompt was not parsed as structured JSON).

    The combined call itself is buffered (raw JSON is never passed to
    ``on_token``); the caller renders the parsed result after the call.
    ``on_token`` is only used for the fallback separate calls, which
    stream live as in the standard pipeline.
    """
    on_start("Summary + Key points")

    transcript = fit_transcript(transcript_text, budget)

    full_prompt = _combined_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript,
        size=size,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Combined", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Timing (TTFT). ───────────────────────────────────────
    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    # The combined call streams RAW JSON (the model's structured output).
    # Buffer those tokens instead of printing them: the caller renders the
    # parsed summary/keypoints after the call completes.  On fallback the
    # separate calls stream live via *on_token* as usual.
    _buffer: list[str] = []

    def _buffer_token(token: str) -> None:
        if token:
            _buffer.append(token)

    text, _usage = call(
        system_prompt(language), full_prompt, on_token=_wrap_token(_buffer_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )

    # Try JSON parsing first.
    try:
        parsed = _combined_task.parse(text)
    except Exception:
        parsed = None
    if parsed:
        return parsed[0], parsed[1], parsed[2], _usage  # (summary, keypoints, title, usage)

    # Fallback: 2 separate calls — track 3 total requests.
    summary_text = _summarize_with_usage(
        llm, content, transcript, language,
        on_start=lambda _: on_start("Summary"), on_token=on_token, size=size,
        budget=budget,
        on_prompt=on_prompt,
        cancel=cancel,
    )[0]

    keypoints_list = _keypoints_with_usage(
        llm, content, transcript, language,
        on_start=lambda _: on_start("Key points"), on_token=on_token, size=size,
        budget=budget,
        on_prompt=on_prompt,
        cancel=cancel,
    )[0]

    on_debug("Combined call returned unparseable JSON; fell back to 2 separate calls.")

    # Build a combined usage that accounts for 3 requests.
    fallback_usage = LlmUsage(request_count=3)
    return summary_text, keypoints_list, "", fallback_usage


# ── Analysis (single-call) helpers ------------------------------------------------


def _analysis_empty(analysis: dict[str, object] | None) -> bool:
    """True when the analysis holds no valid dimension (None, empty, or
    every requested dimension ``None``)."""
    if not analysis:
        return True
    return all(v is None for v in analysis.values())


def _parse_analysis(text: str, dimensions: list[str]) -> dict[str, object] | None:
    """``analysis.parse`` that never raises: a broken parse is None."""
    try:
        return _analysis_task.parse(text, dimensions)
    except Exception:
        return None


def _parse_analysis_object(
    raw: dict[str, object], dimensions: list[str]
) -> dict[str, object] | None:
    """``analysis.parse_object`` that never raises: None on any failure."""
    try:
        return _analysis_task.parse_object(raw, dimensions)
    except Exception:
        return None


def _correction_prompt(original: str, broken: str) -> str:
    """The original task plus the failed reply, asking for the corrected
    JSON (user, 2026-12-12: resolve locally first — ``salvage_json_object``
    — and only then ask the LLM to return a retificado version).

    The broken reply is capped: a looping or huge one must not push the
    transcript out of the context.
    """
    cap = 6000
    shown = broken if len(broken) <= cap else broken[:cap] + "\n[… reply truncated …]"
    return (
        original
        + "\n\n---\nYour previous reply was not a valid JSON object with the "
        "requested analysis keys:\n"
        + shown
        + "\n---\nReturn the complete corrected JSON object only — no "
        "explanation, no code fences, nothing else. If the previous reply was "
        "cut off, complete it from where it stopped."
    )


def _merge_usage(first: LlmUsage, second: LlmUsage) -> LlmUsage:
    """The usage of two calls to the same stage: tokens, times and the
    request count summed; ``truncated``/``repeating`` fire when either
    call carried them; ``ttft`` stays the first call's."""
    return LlmUsage(
        prompt_tokens=first.prompt_tokens + second.prompt_tokens,
        completion_tokens=first.completion_tokens + second.completion_tokens,
        total_tokens=first.total_tokens + second.total_tokens,
        reasoning_tokens=first.reasoning_tokens + second.reasoning_tokens,
        prompt_token_time=first.prompt_token_time + second.prompt_token_time,
        total_token_time=first.total_token_time + second.total_token_time,
        total_time=first.total_time + second.total_time,
        ttft=first.ttft or second.ttft,
        request_count=first.request_count + second.request_count,
        truncated=first.truncated or second.truncated,
        repeating=first.repeating or second.repeating,
    )


def _analyze_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str,
    language: str,
    dimensions: list[str],
    *,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    budget: int | None = None,
    transcript: "Transcript | None" = None,
    cancel: threading.Event | None = None,
) -> tuple[dict[str, object] | None, LlmUsage]:
    """Run the analysis and return (analysis_dict, usage).

    Sends ONE prompt requesting **only** the requested dimensions
    (``sentiment``, ``tone``, ``rhythm``, ``structure``, ``clarity``).
    When the reply holds no valid JSON, the text is first salvaged
    locally (``replies.salvage_json_object`` — a reply cut mid-JSON keeps
    the fields it completed); only when that salvages nothing does a
    second call ask the model for the corrected JSON (user, 2026-12-12:
    resolve locally first, then ask the LLM to return a retificado
    version).  When both fail, returns a dict with all dimensions set to
    ``None`` — the pipeline turns that into a visible notice.

    ``words_per_minute`` for ``rhythm`` is **computed in code**,
    not from the LLM response:
    ``round(transcript.word_count / (content.duration / 60))``.

    Returns ``(analysis_dict, LlmUsage)`` where *analysis_dict* maps
    dimension names to validated sub-dicts (or ``None``); after a
    corrected retry the usage sums both calls (``request_count`` 2).

    The reply is machine JSON and is streamed inside, never shown: when
    *on_token* is ``None`` the request still gets the no-op
    :func:`_no_token`, wrapped with *cancel* so the reply stops when the
    run is cancelled.
    """
    on_start("Analysis")

    transcript_obj = fit_transcript(transcript_text, budget)

    full_prompt = _analysis_task.build_prompt(
        language=language,
        title=content.title,
        description=content.description,
        transcript=transcript_obj,
        dimensions=dimensions,
    )

    # Report the prompt to the caller.
    system_text = system_prompt(language)
    on_prompt("Analysis", system_text, full_prompt)

    # ── Early-cancel check (before the request). ───────────
    if cancel is not None and cancel.is_set():
        raise Cancelled()

    # ── Timing (TTFT). ───────────────────────────────────────
    import time

    request_start_time = time.monotonic()

    call = _complete_for(llm)

    text, usage = call(
        system_prompt(language),
        full_prompt,
        on_token=_wrap_token(on_token if on_token is not None else _no_token, cancel),
        request_start_time=request_start_time,
        **_cancel_kw(cancel),
    )
    # Parse and validate the JSON response.
    analysis = _parse_analysis(text, dimensions)

    if _analysis_empty(analysis):
        # B: the reply may have been cut mid-JSON (the reply limit, a
        # stream that closed early) — salvage the fields that completed
        # before giving up on it (user, 2026-12-12: local first).
        salvaged = salvage_json_object(text)
        if salvaged is not None:
            repaired = _parse_analysis_object(salvaged, dimensions)
            if not _analysis_empty(repaired):
                analysis = repaired

    if _analysis_empty(analysis):
        # C: nothing salvageable — ask the model for the corrected
        # reply, one retry only.
        correction = _correction_prompt(full_prompt, text)
        on_prompt("Analysis (corrected)", system_text, correction)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        text, second_usage = call(
            system_prompt(language),
            correction,
            on_token=_wrap_token(_no_token, cancel),
            request_start_time=time.monotonic(),
            **_cancel_kw(cancel),
        )
        analysis = _parse_analysis(text, dimensions)
        if _analysis_empty(analysis):
            salvaged = salvage_json_object(text)
            if salvaged is not None:
                repaired = _parse_analysis_object(salvaged, dimensions)
                if not _analysis_empty(repaired):
                    analysis = repaired
        usage = _merge_usage(usage, second_usage)

    if analysis is None:
        # No valid JSON from either call → all dimensions are None.
        analysis = {d: None for d in dimensions}

    # Compute words_per_minute for rhythm: only when the LLM returned
    # a valid rhythm dict (with at least one field).  Uses the
    # Transcript object's word_count, not the prompt text.
    if "rhythm" in dimensions and analysis.get("rhythm") is not None:
        if transcript is not None:
            duration = content.duration
            if duration > 0:
                wpm = round(transcript.word_count / (duration / 60))
                analysis["rhythm"]["words_per_minute"] = wpm

    return analysis, usage


# ── Follow-up (multi-turn) helpers ────────────────────────────────────────────


def _assemble_messages(
    system_text: str,
    user_text: str,
    previous: Sequence[tuple[str, str]],
    question: str,
) -> list[dict[str, str]]:
    """Assemble a chat message list for a follow-up turn.

    Returns a list ``[{system}, {user base}, {user q1}, {assistant a1},
    …, {user q_n}, {user new_question}]`` where *previous* is the
    sequence of (question, answer) pairs from earlier turns.

    This is the PREFIX-STABLE format: the first *n+2* messages are
    identical to turn *n* so prompt caches hit.  Only the last user
    message (the new question) differs.
    """
    messages: list[dict[str, str]] = []
    if system_text:
        messages.append({"role": "system", "content": system_text})
    messages.append({"role": "user", "content": user_text})
    for i, (q, a) in enumerate(previous, start=1):
        messages.append({"role": "user", "content": f"Question {i}: {q}"})
        messages.append({"role": "assistant", "content": a})
    messages.append({"role": "user", "content": f"Question {len(previous) + 1}: {question}"})
    return messages


def _follow_up_with_usage(
    llm: Llm,
    content: Content,
    transcript_text: str | None,
    language: str,
    question: str,
    *,
    previous: Sequence[tuple[str, str]] = (),
    on_notice: Callable[[str], None] = lambda _: None,
    on_start: Callable[[str], None] = lambda _: None,
    on_token: Callable[[str], None] | None = None,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
) -> tuple[str, LlmUsage]:
    """Multi-turn follow-up via the LLM (with usage tracking).

    Assembles a message list from the base context (title,
    description and the transcript, via :func:`build_context`) and
    previous question-answer pairs, appends the new question, and
    calls either ``complete_chat_with_usage`` (when available) or
    falls back to the flat two-string format (base context +
    :func:`_fallback_prompt`).

    Returns ``(answer, LlmUsage)``.  When the conversation exceeds the
    model context, oldest pairs are dropped first (:func:`fit_conversation`).
    """
    # Build stable base context.
    system_text, user_text = _questions_task.build_context(
        language=language,
        title=content.title,
        description=content.description,
        transcript_text=transcript_text,
    )

    # Assemble the full message list.
    messages = _assemble_messages(system_text, user_text, previous, question)

    # The flat fallback carries the base context too (title,
    # description, transcript): question and history alone say nothing.
    flat_prompt = user_text + "\n" + _fallback_prompt(question, previous)

    on_start("Follow-up")
    on_prompt("Follow-up", system_text, flat_prompt)

    # Try complete_chat_with_usage (message-list API).
    complete_fn = getattr(llm, "complete_chat_with_usage", None)
    if callable(complete_fn):
        text, usage = complete_fn(messages, on_token=_wrap_token(on_token, cancel))
        return text, usage

    # Fallback: flat two-string prompt via complete().
    call = _complete_for(llm)
    text, usage = call(
        system_text, flat_prompt, on_token=_wrap_token(on_token, cancel),
        cancel=cancel,
    )
    return text, usage
