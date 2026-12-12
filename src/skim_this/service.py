"""``skim_this.service`` — the request wiring shared by the CLI and the GUI.

A summarize run is more than the orchestration in :mod:`skim_this.pipeline`:
the report history (a stored report is served instead of asking the LLM
again, and every successful run is stored), the YouTube cache (a video
already processed does not go back to YouTube) and the background model
build (the model loads in a thread while the video is fetched).  The CLI
did all of that itself; the GUI must not repeat the wiring, so it lives
here, in the library.

The CLI and the GUI build a :class:`SummaryRequest` (the URL, the resolved
settings and the content options) and use the functions of this module
around it.  This module does no UI — no Rich, no Typer, no environment —
and it only ever imports the other library modules (``config``, ``cache``,
``history``, ``llm``, ``models``, ``youtube``); the ``skim_this.api``
facade re-exports these names for convenience.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from skim_this.cache import YoutubeCache, cached_fetchers
from skim_this.config import (
    LlmSettings,
    data_dir as default_data_dir,
)
from skim_this.history import HistoryEntry, ReportHistory, history_key
from skim_this.llm import make_llm
from skim_this.llm.base import LlmConfig
from skim_this.llm.lazy import LazyLlm
from skim_this.llm.providers import get_provider
from skim_this.models import Report, Transcript, Content
from skim_this.storage import STORE_FILE
from skim_this.youtube import parse_video_id

# ── 1. The request ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SummaryRequest:
    """One summarize request, as asked for: the URL, the resolved LLM
    settings and the content options.

    ``key()`` is the history key for this request — the source kind
    prefix (``"youtube"`` or a source kind like ``"text"``, ``"file"``,
    ``"webpage"``) followed by ``":"`` and a SHA-256 hash that covers
    the request fields (provider, model, sections, options, etc.).  The
    source-specific canonical value is included in the hash so that
    identical inputs always produce the same key, regardless of the
    process that generated the request.
    """

    url: str
    settings: LlmSettings
    source_kind: str = "youtube"
    lang: str | None = None
    output_language: str = "English"
    sections: tuple[str, ...] = ("summary", "keypoints")
    size: str = "l"
    max_chars: int | None = None
    questions: tuple[str, ...] = ()
    analysis_dimensions: tuple[str, ...] | None = None
    think: bool = False
    refresh: bool = False

    def _canonical(self) -> str | bytes:
        """Return the source-specific canonical value for the hash."""
        if self.source_kind == "youtube":
            # Extract the 11-char video ID from the URL without
            # strict URL validation (so tests with fake URLs work).
            import re
            m = re.search(r"([A-Za-z0-9_-]{11})", self.url)
            return m.group(1) if m else self.url
        if self.source_kind == "webpage":
            # Normalize: lowercase scheme+host, keep path/query as-is
            from urllib.parse import urlparse
            parsed = urlparse(self.url)
            normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}{parsed.query}"
            return normalized
        # "text" and "file" — caller must pass the appropriate data
        # via a helper or subclass. For backward compatibility return
        # the URL as-is (this path is only used through the facade).
        return self.url

    def key(self) -> str:
        """The history key of this request (see :func:`~skim_this.history.history_key`)."""
        return history_key(
            video_id=self.url,  # For YouTube; _canonical() uses the source_kind-specific value
            source_kind=self.source_kind,
            canonical_value=self._canonical(),
            provider=self.settings.provider,
            model=self.settings.model,
            lang=self.lang,
            output_language=self.output_language,
            sections=self.sections,
            size=self.size,
            max_chars=self.max_chars,
            questions=self.questions,
            analysis_dimensions=self.analysis_dimensions,
            think=self.think,
            max_tokens=self.settings.max_tokens,
        )


# ── 2. The report history ───────────────────────────────────────────────────────


def open_history(data_dir: Path | str | None = None) -> ReportHistory:
    """The report history: the ``reports`` table of the one database
    (``storage.STORE_FILE``) in *data_dir*, else in the standard data
    folder (:func:`skim_this.config.data_dir`).

    The constructor does no I/O: the folders and the file appear on the
    first write, and a read when the file does not exist is a miss that
    does not create it.
    """
    if data_dir is None:
        data_dir = default_data_dir()
    return ReportHistory(Path(data_dir) / STORE_FILE)


def stored_report(
    history: ReportHistory,
    request: SummaryRequest,
) -> tuple[HistoryEntry, Report] | None:
    """The report stored for *request* — the entry and the report — or
    ``None`` on a miss (a storage problem is a miss, never an error)."""
    key = request.key()
    entry = history.entry(key)
    if entry is None:
        return None
    report = history.get(key)
    if report is None:
        return None
    return entry, report


def stored_report_with_other_questions(
    history: ReportHistory,
    request: SummaryRequest,
) -> tuple[HistoryEntry, Report] | None:
    """The stored report of *request* with other questions, or ``None``.

    A rerun that changed only the questions (user, 2026-12-06): every other
    field of the request matches a stored row, so that row's sections are
    exactly what this request would compute — the questions are answered from
    the transcript and do not affect the other sections.  The stored questions
    go back into the request to recompute its key: a match means the stored
    row is the same request with other questions.  Newest first; a storage
    problem is a miss, never an error.
    """
    for entry in history.entries():
        candidate = replace(request, questions=entry.questions)
        if candidate.key() == entry.key:
            report = history.get(entry.key)
            if report is not None:
                return entry, report
    return None


def remember(
    history: ReportHistory,
    request: SummaryRequest,
    report: Report,
    *,
    model: str | None,
) -> None:
    """Store *report* under *request*'s key, with the request's provider,
    *model* (the resolved, full name) and the request's sections.

    Replaces any row with that key; a storage problem is a no-op, never
    an error (a failed write must not fail a successful run).
    """
    history.put(
        request.key(),
        report,
        provider=request.settings.provider,
        model=model,
        sections=request.sections,
        url=request.url,
        lang=request.lang,
        size=request.size,
        questions=request.questions,
        refresh=request.refresh,
        think=request.think,
        output_language=request.output_language,
    )


# ── 3. The YouTube cache ────────────────────────────────────────────────────────


def open_cache(data_dir: Path | str | None = None) -> YoutubeCache:
    """The YouTube cache: the ``videos``/``transcripts`` tables of the one
    database (``storage.STORE_FILE``) in *data_dir*, else in the standard
    data folder (:func:`skim_this.config.data_dir`).

    The constructor does no I/O: the folders and the file appear on the
    first write, and a read when the file does not exist is a miss that
    does not create it.
    """
    if data_dir is None:
        data_dir = default_data_dir()
    return YoutubeCache(Path(data_dir) / STORE_FILE)


def youtube_fetchers(
    data_dir: Path | str | None = None,
    *,
    refresh: bool = False,
    on_hit: Callable[[str], None] | None = None,
) -> tuple[Callable[[str], Content], Callable[[Content, str | None], Transcript]]:
    """The ``(fetch_metadata, fetch_transcript)`` pair of
    :func:`~skim_this.cache.cached_fetchers` over the ``YoutubeCache`` at
    the one database (``storage.STORE_FILE``) in *data_dir*, else in the
    standard data folder (:func:`skim_this.config.data_dir`).

    *refresh* never reads the cache — it always fetches — but still stores
    the result; *on_hit* is called with ``"metadata"`` or ``"transcript"``
    every time a value comes from the cache.
    """
    cache = open_cache(data_dir)
    return cached_fetchers(cache, refresh=refresh, on_hit=on_hit)


# ── 4. The model ────────────────────────────────────────────────────────────────


def start_llm(
    settings: LlmSettings,
    *,
    timeout: int = 120,
    think: bool = False,
    cancel: threading.Event | None = None,
    make: Callable[..., object] | None = None,
) -> LazyLlm:
    """Build the LLM in a background thread (a :class:`LazyLlm`).

    The build goes through *make* (``make(provider, model, api_base,
    api_key, timeout=…)``), which defaults to :func:`make_llm` — looked up
    in this module when this function is called, so a stand-in can replace
    it.  ``think=True`` and ``max_tokens=settings.max_tokens`` are added to
    the build call only when set, so a stand-in *make* that takes only the
    settings keeps working; *cancel* — the job's Stop event, so pressing
    Stop ends the build during the model load (user, 2026-12-10) — is
    added the same way, only when given.

    The placeholder config (shown while loading) includes the provider,
    the model (or ``(resolving…))``), the base URL (or the provider's
    default, or ``""`` for a provider with no server), the API key and the
    timeout.
    """
    builder = make if make is not None else make_llm

    def _build() -> object:
        extra: dict[str, object] = {}
        if think:
            extra["think"] = True
        if settings.max_tokens is not None:
            extra["max_tokens"] = settings.max_tokens
        if cancel is not None:
            extra["cancel"] = cancel
        return builder(
            settings.provider,
            settings.model,
            settings.api_base,
            settings.api_key,
            timeout=timeout,
            **extra,
        )

    def _best_effort_config() -> LlmConfig:
        base = settings.api_base
        if not base:
            base = get_provider(settings.provider).base_url
        return LlmConfig(
            provider=settings.provider,
            model=settings.model or "(resolving…)",
            base_url=base if base else "",
            api_key=settings.api_key,
            timeout=timeout,
        )

    return LazyLlm(_build, config=_best_effort_config())


def resolved_model(llm: object, fallback: str | None) -> str | None:
    """The (full, resolved) model name the session was built with —
    ``llm._config.model`` when there is one, else *fallback* (the model as
    asked for; ``None`` when automatic and unresolved)."""
    config = getattr(llm, "_config", None)
    model = getattr(config, "model", None) if config is not None else None
    return model or fallback
