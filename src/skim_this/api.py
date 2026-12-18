"""skim_this.api — the public API to import from.

The CLI imports only from here (plus ``skim_this.render``).  Other
scripts and GUI code use the same facade: no Typer, no CLI, no MLX
engine are loaded when you import it.
"""

from __future__ import annotations

# ── sources ────────────────────────────────────────────────────────────────────

from skim_this.youtube import (
    InvalidUrlError,
    NoTranscriptError,
    TranscriptBlockedError,
    VideoNotFoundError,
    VideoUnavailableError,
    YoutubeError,
    fetch_metadata,
    fetch_transcript,
    parse_video_id,
)

# ── data ───────────────────────────────────────────────────────────────────────

from skim_this.models import (
    Chapter,
    ChapterSummary,
    Report,
    Transcript,
    TranscriptLine,
    Content,
)

from skim_this.tasks.questions import (
    QAPair,
)

# ── providers ──────────────────────────────────────────────────────────────────

from skim_this.llm.providers import (
    available_providers,
    get_provider,
)
from skim_this.llm.providers.base import (
    Capabilities,
    Provider,
)

# ── sessions ───────────────────────────────────────────────────────────────────

from skim_this.llm import (
    make_llm,
    _follow_up_with_usage,
)
from skim_this.llm.base import (
    Cancelled,
    Llm,
    LlmConfig,
    LlmError,
    LlmUsage,
    NotSupportedError,
)
from skim_this.llm.lazy import LazyLlm

# ── model choice ───────────────────────────────────────────────────────────────

from skim_this.llm.selection import (
    NoModelError,
    candidate_models,
    resolve_model,
    score_model,
    select_text_model,
)

# ── fitting the context ────────────────────────────────────────────────────────

from skim_this.llm.budget import (
    chat_context_chars,
    fit_chat_history,
    fit_transcript,
    transcript_budget,
)

# ── orchestration ──────────────────────────────────────────────────────────────

from skim_this.pipeline import (
    run,
)

# ── cache ──────────────────────────────────────────────────────────────────────

from skim_this.cache import (
    YOUTUBE_FILE,
    YoutubeCache,
    cached_fetchers,
)
from skim_this.config import (
    cache_dir as resolve_cache_dir,
    data_dir as resolve_data_dir,
)
from skim_this.storage import STORE_FILE, ensure_migrated

# ── report history ────────────────────────────────────────────────────────────

from skim_this.history import (
    ReportHistory,
    HistoryEntry,
    HISTORY_FILE,
    history_key,
    report_to_data,
    report_from_data,
)

# ── finding a running server (34b) ────────────────────────────────────────────

from skim_this.llm.discover import (
    DISCOVERY_PROVIDERS,
    Found,
    NoServerFound,
    discover,
    server_max_chars,
)
from skim_this.config import provider_chosen

# ── settings (entry points only) ───────────────────────────────────────────────

from skim_this.config import (
    LlmSettings,
    DEFAULT_API_KEY,
    DEFAULT_PROVIDER,
    context_tokens,
    resolve as resolve_settings,
)

# ── reference ──────────────────────────────────────────────────────────────────

from skim_this.tasks.languages import (
    LANGUAGES,
    resolve_language_name,
)
from skim_this.tasks.sizes import (
    DEFAULT_SIZE,
    SIZES,
)

# ── about ──────────────────────────────────────────────────────────────────────

from skim_this.about import (
    EnvironmentInfo,
    environment_info,
    format_environment,
)
from skim_this.sections import (
    CHOICES,
    SectionsError,
    parse_sections,
)

#: Public alias for ``CHOICES``, for the CLI and callers.
SECTION_CHOICES: str = CHOICES

# ── request wiring (32a) ──────────────────────────────────────────────────────

from skim_this.service import (
    SummaryRequest,
    open_history,
    stored_report,
    remember,
    youtube_fetchers,
    start_llm,
    resolved_model,
)

# ── source adapters (tasks 03–05, exposed in task 06) ────────────────────────

from skim_this.sources import (
    SourceError,
    FileError,
    FileNotAllowedError,
    FileReadError,
    TextEmptyError,
    WebpageError,
    WebpageFetchError,
    WebpageNoTextError,
    FileSource,
    WebpageSource,
    YoutubeSource,
    TextSource,
)

__all__: tuple[str, ...] = (
    # sources
    "parse_video_id",
    "fetch_metadata",
    "fetch_transcript",
    "YoutubeError",
    "InvalidUrlError",
    "VideoNotFoundError",
    "VideoUnavailableError",
    "NoTranscriptError",
    "TranscriptBlockedError",
    # data
    "Chapter",
    "ChapterSummary",
    "Content",
    "Transcript",
    "TranscriptLine",
    "Report",
    "QAPair",
    # providers
    "Provider",
    "Capabilities",
    "get_provider",
    "available_providers",
    # sessions
    "Llm",
    "LlmConfig",
    "LlmUsage",
    "LlmError",
    "NotSupportedError",
    "Cancelled",
    "make_llm",
    "LazyLlm",
    # model choice
    "NoModelError",
    "resolve_model",
    "candidate_models",
    "score_model",
    "select_text_model",
    # fitting the context
    "transcript_budget",
    "fit_transcript",
    # orchestration
    "run",
    "summarize",
    "summarize_text",
    "summarize_file",
    "summarize_webpage",
    "follow_up",
    # source adapters (task 06)
    "SourceError",
    "FileError",
    "FileNotAllowedError",
    "FileReadError",
    "TextEmptyError",
    "WebpageError",
    "WebpageFetchError",
    "WebpageNoTextError",
    "FileSource",
    "WebpageSource",
    "YoutubeSource",
    "TextSource",
    # cache
    "YoutubeCache",
    "cached_fetchers",
    "YOUTUBE_FILE",
    "resolve_cache_dir",
    "resolve_data_dir",
    # the one database (storage)
    "STORE_FILE",
    "ensure_migrated",
    # report history
    "ReportHistory",
    "HistoryEntry",
    "HISTORY_FILE",
    "history_key",
    "report_to_data",
    "report_from_data",
    # settings (entry points only)
    "LlmSettings",
    "resolve_settings",
    # reference
    "LANGUAGES",
    "resolve_language_name",
    "SIZES",
    "DEFAULT_SIZE",
    # about
    "EnvironmentInfo",
    "environment_info",
    "format_environment",
    # sections
    "parse_sections",
    "SectionsError",
    "SECTION_CHOICES",
    # request wiring shared by the CLI and the GUI (32a)
    "SummaryRequest",
    "open_history",
    "stored_report",
    "remember",
    "youtube_fetchers",
    "start_llm",
    "resolved_model",
    # finding a running server when none was chosen (34b)
    "discover",
    "server_max_chars",
    "Found",
    "NoServerFound",
    "DISCOVERY_PROVIDERS",
    "provider_chosen",
)


def _run_source(
    source: object,
    *,
    llm: object | None = None,
    provider: str | None = None,
    model: str | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    timeout: int = 120,
    think: bool = False,
    max_tokens: int | None = None,
    store: bool = True,
    **options: object,
) -> Report:
    """Run a full summarization given a source adapter.

    *source* is any of the four source classes
    (:class:`~skim_this.sources.YoutubeSource`,
    :class:`~skim_this.sources.TextSource`,
    :class:`~skim_this.sources.WebpageSource`,
    :class:`~skim_this.sources.FileSource`).  The function extracts
    ``(Content, Transcript | None)`` from it, injects fetchers into
    :func:`~skim_this.pipeline.run`, builds the LLM (when
    *llm* is ``None``), and stores the result in history.

    *store* (default ``True``) reads and writes the one database: the
    history-first replay, the YouTube cache and remembering the result.
    With ``False`` the run is ephemeral — no database is opened (the CLI
    passes ``store=False``; decision of 2026-12-16, plano-cli-efemero).

    This is the private shared path used by
    :func:`summarize`, :func:`summarize_text`, :func:`summarize_file`,
    and :func:`summarize_webpage`.
    """
    if llm is not None and (provider is not None or model is not None
                             or api_base is not None or api_key is not None):
        raise ValueError(
            "Cannot pass both 'llm' and any of provider, model, "
            "api_base, api_key"
        )

    # ``no_llm`` through the facades' options (the CLI's --no-llm): no
    # session is built, the pipeline runs without an LLM, and the database
    # stays out (the old CLI rule: a --no-llm run neither reads nor writes
    # the history).
    no_llm = bool(options.pop("no_llm", False))

    # For YouTube: we do NOT call source.fetch() here; run() will use
    # the injected fetchers (tests provide them via **options).  For
    # non-YouTube we call source.fetch() and inject the result so run()
    # doesn't attempt a YouTube fetch on a non-YouTube URL.
    has_transcript_method = (
        hasattr(source, "transcript")
        and callable(getattr(source, "transcript", None))
    )

    source_kind = "youtube"

    if not has_transcript_method:
        # Non-YouTube: fetch() returns (Content, Transcript).
        content, transcript = source.fetch()  # type: ignore[return-value]
        # Inject fetchers so run() uses the source's data.
        options.setdefault("fetch_metadata", lambda _url: content)  # type: ignore[assignment]
        options.setdefault("fetch_transcript", lambda c, lang=None: transcript)  # type: ignore[assignment]
        source_kind = content.source_kind
        # TextSource and FileSource carry no .url — the Content does
        # ("text:" for both kinds); a WebpageSource's Content.url is the
        # page URL, exactly like source.url.  (Bug fixed 2026-12-16: this
        # line used to read source.url unconditionally, which crashed
        # every summarize_text/summarize_file call.)
        source_url = content.url
    else:
        source_url = source.url  # type: ignore[attr-defined]

    # Build the request for history keying.
    if llm is None and not no_llm:
        extra: dict[str, object] = {}
        if think:
            extra["think"] = True
        if max_tokens is not None:
            extra["max_tokens"] = max_tokens
        llm = make_llm(
            provider if provider is not None else DEFAULT_PROVIDER,
            model,
            api_base,
            api_key if api_key is not None else DEFAULT_API_KEY,
            timeout=timeout,
            **extra,
        )

    request = SummaryRequest(
        url=source_url,
        settings=LlmSettings(
            provider=provider if provider is not None else DEFAULT_PROVIDER,
            model=model,
            api_base=api_base,
            api_key=api_key if api_key is not None else DEFAULT_API_KEY,
            max_tokens=max_tokens,
        ),
        source_kind=source_kind,
        lang=options.get("lang"),  # type: ignore[arg-type]
        output_language=options.get("output_language", "English"),  # type: ignore[arg-type]
        sections=options.get("sections", ("summary", "keypoints")),  # type: ignore[arg-type]
        size=options.get("size", "l"),  # type: ignore[arg-type]
        max_chars=options.get("max_chars"),  # type: ignore[arg-type]
        questions=options.get("questions", ()),  # type: ignore[arg-type]
        analysis_dimensions=options.get("analysis_dimensions"),  # type: ignore[arg-type]
        think=think,
        refresh=options.get("refresh", False),  # type: ignore[arg-type]
    )

    history = None
    if store and not no_llm:
        # Determine data_dir and cache_dir for this run.  The one database
        # lives in the data folder; the cache folder is only the migration
        # source of the legacy youtube.sqlite (ensure_migrated).
        data_dir = resolve_data_dir()
        cache_dir = resolve_cache_dir()
        ensure_migrated(data_dir, cache_dir)

        # Check history cache first (works for all source kinds).
        history = open_history(data_dir)
        cached = stored_report(history, request)
        if cached is not None:
            entry, report = cached
            return report

    # No cache hit (or storage off): run the pipeline.  For YouTube the
    # injected fetchers come from the test (tests pass fetch_metadata and
    # fetch_transcript via **options); only when no test-provided fetchers
    # exist do we apply the YouTube cache — and only when storing.
    if store and source_kind == "youtube":
        # Test may have injected its own fetchers; only apply cache
        # when none were provided.
        if "fetch_metadata" not in options or "fetch_transcript" not in options:  # type: ignore[operator]
            fetchers = youtube_fetchers(data_dir, refresh=options.get("refresh", False))  # type: ignore[assignment]
            options["fetch_metadata"] = fetchers[0]  # type: ignore[arg-type]
            options["fetch_transcript"] = fetchers[1]  # type: ignore[arg-type]

    result, _ = run(
        source_url,
        llm=llm,
        **options,
    )

    if store and history is not None:
        # Remember in history (all source kinds).
        model_name = resolved_model(llm, model)
        remember(history, request, result, model=model_name)

    return result

def summarize(
    url: str,
    *,
    llm: object | None = None,
    provider: str | None = None,
    model: str | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    timeout: int = 120,
    think: bool = False,
    max_tokens: int | None = None,
    **options: object,
) -> Report:
    """Convenience function to summarize a YouTube video.

    With no arguments beyond *url* the session defaults to LM Studio
    (the local default).  Pass ``llm`` to supply your own session, or
    pass explicit provider/model/base/key to build one from scratch.
    *think* and *max_tokens* (when set) go to ``make_llm``; they are
    ignored when *llm* is given.

    Raises ``ValueError`` when *llm* is given together with
    *provider*, *model*, *api_base*, or *api_key*.
    """
    return _run_source(
        YoutubeSource(url),
        llm=llm,
        provider=provider,
        model=model,
        api_base=api_base,
        api_key=api_key,
        timeout=timeout,
        think=think,
        max_tokens=max_tokens,
        **options,
    )


def summarize_text(
    text: str,
    *,
    title: str | None = None,
    description: str | None = None,
    file_name: str | None = None,
    **options: object,
) -> Report:
    """Summarize raw text content.

    *text* is the body; optional *title*, *description*, and
    *file_name* follow the same rules as :class:`~skim_this.sources.TextSource`.
    When *file_name* is set, the source kind is ``"file"`` and the title
    falls back to the file's stem; without it, kind stays ``"text"``.

    Returns a :class:`~skim_this.models.Report`.
    """
    return _run_source(
        TextSource(text, title=title, description=description, file_name=file_name),
        **options,
    )


def summarize_file(
    path: str,
    **options: object,
) -> Report:
    """Summarize a local text file.

    Accepted extensions: ``.txt``, ``.md``, ``.markdown``, ``.html``,
    ``.htm``.  UTF-8 decoded (fallback to latin-1).  Title derived from
    the file content (first ``#`` heading for ``.md``, ``<title>`` tag
    for ``.html``).

    Returns a :class:`~skim_this.models.Report`.
    """
    return _run_source(
        FileSource(path),
        **options,
    )


def summarize_webpage(
    url: str,
    **options: object,
) -> Report:
    """Summarize a web page/article.

    Fetches the page, extracts visible text (stripping script/style/nav/
    header/footer/aside), and returns a :class:`~skim_this.models.Report`
    with ``source_kind="webpage"``.

    Raises :class:`~skim_this.sources.WebpageFetchError` on network
    failure, :class:`~skim_this.sources.WebpageNoTextError` when the
    extracted text is too short.
    """
    return _run_source(
        WebpageSource(url),
        **options,
    )


# ── Follow-up (multi-turn) ───────────────────────────────────────────────────


def follow_up(
    report: Report,
    question: str,
    *,
    previous: Sequence[tuple[str, str]] = (),
    **options: object,
) -> tuple[str, LlmUsage]:
    """Answer a follow-up question about a stored report.

    *previous* is a sequence of ``(question, answer)`` pairs from
    earlier turns.  Returns ``(answer_string, LlmUsage)``.

    The request carries the source: title, description and the
    transcript (fitted to the model context, like the web page's
    chat).  Uses ``complete_chat_with_usage`` when the LLM supports
    it, otherwise falls back to a flat two-string prompt.  The
    conversation history fills what the transcript leaves — evicted
    from the front when it exceeds the model context
    (:func:`fit_chat_history`).
    """
    # Build the LLM (or use one passed via options).
    llm = options.get("llm")  # type: ignore[assignment]
    provider = options.get("provider")  # type: ignore[arg-type]
    model = options.get("model")  # type: ignore[arg-type]
    api_base = options.get("api_base")  # type: ignore[arg-type]
    api_key = options.get("api_key")  # type: ignore[arg-type]
    think = options.get("think", False)  # type: ignore[arg-type]
    max_tokens = options.get("max_tokens")  # type: ignore[arg-type]
    timeout = options.get("timeout", 120)  # type: ignore[arg-type]

    if llm is None:
        extra: dict[str, object] = {}
        if think:
            extra["think"] = True
        if max_tokens is not None:
            extra["max_tokens"] = max_tokens
        llm = make_llm(
            provider if provider is not None else DEFAULT_PROVIDER,
            model,
            api_base,
            api_key if api_key is not None else DEFAULT_API_KEY,
            timeout=timeout,
            **extra,
        )

    # Build the context: the transcript is the chat's core context
    # (the web page's chat policy) — fitted to the model context
    # first, then the conversation history fills what is left.
    transcript_text = report.transcript.text if report.transcript else None

    reserve_answer = getattr(getattr(llm, "_config", None), "max_tokens", 4096)
    if not isinstance(reserve_answer, int) or reserve_answer <= 0:
        reserve_answer = 4096

    ctx_chars = chat_context_chars(llm, reserve_answer, context_tokens())
    if transcript_text and ctx_chars is not None:
        transcript_text = fit_transcript(transcript_text, ctx_chars)
    pairs_to_send, notice = fit_chat_history(
        ctx_chars, len(transcript_text) if transcript_text else 0,
        list(previous),
    )
    if notice:
        options.get("on_notice", lambda _: None)(notice)  # type: ignore[arg-type]

    return _follow_up_with_usage(
        llm,
        report.content,
        transcript_text,
        options.get("output_language", "English"),  # type: ignore[arg-type]
        question,
        previous=pairs_to_send,
        on_notice=options.get("on_notice", lambda _: None),  # type: ignore[arg-type]
        on_token=options.get("on_llm_token"),  # type: ignore[arg-type]
        on_prompt=options.get("on_prompt", lambda *a, **kw: None),  # type: ignore[arg-type]
        cancel=options.get("cancel"),  # type: ignore[arg-type]
    )
