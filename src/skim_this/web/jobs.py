"""32e — ``skim_this.web.jobs``: one run at a time, its events, and the real runner.

- ``RunSpec`` (frozen dataclass): ``url``, ``sections=("summary", "keypoints")``,
  ``lang=None``, ``size="l"``, ``questions=()``, ``analysis=()``, ``think=False``,
  ``refresh=False`` (legacy: an alias of both refresh flags),
  ``refresh_report=False`` (ignore the stored report), ``refresh_source=False``
  (refetch the source; web sources only), ``report_key=""`` (resume a stored
  report: only the sections it lacks are computed and merged back under the
  same key).
- ``Busy(Exception)`` with ``job_id``.
- ``Job``: ``id`` (a non-empty string), ``spec``, ``cancel`` (``threading.Event``),
  ``emit(event)`` (numbered from 0; anything after the terminal event is ignored),
  ``finished`` (the terminal event was emitted), ``events`` (a copy of the list) and
  ``stream(after=-1, *, heartbeat=15.0)``: yields ``(id, event)`` for every event
  after *after*, waiting for new ones (``threading.Condition``); while it waits
  longer than *heartbeat* seconds it yields ``None``; it ends after the terminal
  event (at once when that was already delivered).
- ``JobManager(*, runner=None, keep=10)``: ``start(spec) -> Job`` runs
  ``runner(spec, job.emit, job.cancel)`` in a daemon thread and raises
  ``Busy(running.id)`` while another job is not finished; ``get(id)``;
  ``cancel(id) -> bool`` (``False`` for an unknown id); only the last *keep* jobs are
  kept.  ``current``: the last job started (``None`` before any; read-only; not
  cleared when finished).  The thread guarantees **exactly one terminal event**:
  ``Cancelled`` → ``cancelled``; any other exception → ``error`` with
  ``events.error_message``; a runner that returns without one → ``error`` ``The
  run ended without a result.``.  The default runner is ``run_summary``, looked up
  in ``skim_this.web.jobs`` when the job starts.
- ``run_summary(spec, emit, cancel, *, data_dir=None, cache_dir=None, env=None)``:
  the saved GUI settings (``settings.load``) → ``settings.automatic(saved, env)``:
  when automatic (no provider, base URL or model chosen), the history is checked
  with each provider of ``DISCOVERY_PROVIDERS`` in turn (unless ``refresh_report`` or the legacy ``refresh``), then
  ``discover()`` resolves the server, a ``notice`` event is emitted when the found
  server has a note, and the run uses the provider, base URL and model found (with
  ``max_chars`` = the server's limit); when not automatic: the same as below,
  using the chosen provider (``max_chars`` = ``server_max_chars`` of its
  address, 41) → a
  ``SummaryRequest`` (``output_language`` =
  ``resolve_language_name(lang)`` or ``"English"``; its sections are the spec's
  plus ``"analysis"`` when asked, never ``"questions"``) → the history
  (``open_history(data_dir)``): unless ``refresh_report`` (or the legacy
   ``refresh``), a stored report gives
  ``history`` + ``done(from_history=True)`` and nothing else (no model, no YouTube)
  → else ``start_llm(settings, think=spec.think, make=…)``,
  ``youtube_fetchers(data_dir, refresh=… (``refresh_source`` or the legacy
  flag), on_hit=…)``, and
  ``pipeline.run(..., streaming=True, cancel=cancel)`` with every callback turned
  into an event (each token carries the current stage) → ``remember`` with
  ``resolved_model`` → ``done(from_history=False)``.  Errors are raised to the
  thread, so nothing is remembered after a failure.  A cancel keeps the
  finished sections: a partial report goes out as ``done(cancelled=True)``
  (a plain ``cancelled`` when no section finished yet), and a partial with
  at least one finished section is stored — under the gathered sections'
  key — so a later request can resume it.  A resume (a spec with
  ``report_key``, e.g. "Request Chapter Summaries") finds the stored report,
  computes only the sections it lacks and merges them back under the same
  key (the stored report grows; when it already has everything, the stored
  report is served, no LLM).  A rerun that changed only the questions (user,
  2026-12-06) reuses the stored report of the same request with other
  questions — the sections do not depend on the questions, they are answered
  from the transcript — and answers only the questions; changing any other
  parameter still recomputes everything.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from skim_this.llm.base import Cancelled

_log = logging.getLogger("skim_this.web.jobs")
from skim_this.history import HistoryEntry, ReportHistory
from skim_this.llm.discover import DISCOVERY_PROVIDERS, discover
from skim_this.llm.providers import get_provider
from skim_this.llm.selection import resolve_model
from skim_this.models import Report
from skim_this.pipeline import run as pipeline_run
from skim_this.service import SummaryRequest, open_history, remember, resolved_model, start_llm, stored_report, stored_report_with_other_questions, youtube_fetchers
from skim_this.tasks.languages import _detect_question_language, resolve_language_name
from . import events
from .settings import WebSettings, automatic, effective, load, settings_path


def _stored(store: ReportHistory, report_key: str) -> "tuple[HistoryEntry, Report] | None":
    """The (entry, report) stored under *report_key*, or ``None``: the key is
    tried as given, then by its hash part (after the ``kind:`` prefix) — a
    client keeps whatever key the ``done`` event gave it."""
    candidates = [report_key]
    if ":" in report_key:
        candidates.append(report_key.rsplit(":", 1)[1])
    for key in candidates:
        entry = store.entry(key)
        if entry is None:
            continue
        report = store.get(key)
        if report is not None:
            return entry, report
    return None


def _has_section(report: Report, section: str) -> bool:
    """Whether *report* already carries the result of *section*."""
    if section == "summary":
        return report.summary is not None
    if section == "keypoints":
        return report.keypoints is not None
    if section == "chapters":
        return report.chapters is not None  # [] = the source has no chapters
    if section == "questions":
        return bool(report.questions)
    if section == "analysis":
        return report.analysis is not None
    return False


def _merge_into(store: ReportHistory, entry: HistoryEntry, stored: Report,
                new: Report, sections: "list[str]") -> Report:
    """Merge the finished *sections* of *new* into *stored* and store the
    result under *entry*'s key (the stored report grows; it is not replaced
    by a fragment).  A storage problem is a no-op, as in ``put``."""
    updates: dict[str, object] = {}
    for s in sections:
        if s == "summary":
            updates["summary"] = new.summary
        elif s == "keypoints":
            updates["keypoints"] = new.keypoints
        elif s == "chapters":
            updates["chapters"] = new.chapters
        elif s == "questions":
            updates["questions"] = new.questions
        elif s == "analysis":
            updates["analysis"] = new.analysis
    merged = dataclasses.replace(stored, **updates)
    merged_sections = tuple(sorted(set(entry.sections) | set(sections)))
    store.put(
        entry.key,
        merged,
        provider=entry.provider,
        model=entry.model,
        sections=merged_sections,
        url=entry.url,
        lang=entry.lang,
        size=entry.size,
        questions=entry.questions,
        refresh=entry.refresh,
        think=entry.think,
        output_language=entry.output_language,
    )
    return merged


def _auto_key_model(settings: Any, provider: str) -> str:
    """The model *provider* would actually use when the saved model is empty.

    14d (user, 2026-12-05): the history key must carry the model that does
    the work, or every automatic-model run collapses into one stored row — a
    run with another model loaded in the server hits the first one's row
    instead of storing its own.  Resolving is one listing call (no probe, no
    load); any failure gives "" — the old behaviour, the key carries no
    model.
    """
    try:
        prov = get_provider(provider, base_url=settings.api_base,
                            api_key=settings.api_key, timeout=10)
        return resolve_model(prov, None, timeout=10) or ""
    except Exception:
        return ""


def run_summary(spec: "RunSpec", emit: "Callable[[dict], None]", cancel: "threading.Event",
                *, data_dir: "str | Path | None" = None, cache_dir: "str | Path | None" = None,
                env: "dict[str, str] | None" = None) -> None:
    """One real run: load settings, build request, check history, run pipeline, remember."""
    from skim_this.youtube import (
        InvalidUrlError,
        NoTranscriptError,
        TranscriptBlockedError,
        VideoNotFoundError,
        VideoUnavailableError,
    )

    saved = load(settings_path(data_dir))
    is_auto = automatic(saved, env=env)
    settings = effective(saved, env=env)

    # 14d: the history key must carry the model that will actually do the
    # work.  With an automatic model (empty) every model collapsed into one
    # key: a run with another model loaded in the server hit the stored row
    # of the first one instead of storing its own (user, 2026-12-05).  The
    # effective model is resolved up front — one listing call per candidate,
    # no probe — so the key identifies the model per se: one stored report
    # per model effectively used.  A failure to resolve leaves it empty (the
    # old behaviour).
    key_models: dict[str, str] = {}
    if not settings.model:
        for name in (DISCOVERY_PROVIDERS if is_auto else [settings.provider]):
            resolved = _auto_key_model(settings, name)
            if resolved:
                key_models[name] = resolved
        if key_models:
            _log.info("history key models (automatic model): %s", key_models)

    lang = spec.lang
    output_lang = resolve_language_name(lang) if lang else "English"
    sections = list(spec.sections)
    if spec.analysis and "analysis" not in sections:
        sections.append("analysis")

    history_store = open_history(data_dir)

    # ── Resume (a report_key, e.g. "Request Chapter Summaries"): the stored
    # report is the base.  Only the sections it lacks are computed, and the
    # result is merged back under the same key, so the stored report grows
    # instead of being replaced by a fragment.
    resume_entry: HistoryEntry | None = None
    resume_report: Report | None = None
    url = spec.url  # a resume uses the stored report's url (the client sends none)
    if spec.report_key:
        found = _stored(history_store, spec.report_key)
        if found is None:
            _log.info("resume: key not found in history (%s)", spec.report_key)
            emit(events.error("Report not found."))
            return
        resume_entry, resume_report = found
        if resume_entry.url:
            url = resume_entry.url
        if resume_entry.lang:
            lang = resume_entry.lang
        if resume_entry.output_language:
            output_lang = resume_entry.output_language
        missing = [s for s in sections if not _has_section(resume_report, s)]
        if not missing:
            _log.info("resume: nothing missing, serving the stored report key=%s",
                      resume_entry.key)
            emit(events.history(resume_entry))
            emit(events.done(resume_report, model=resume_entry.model, from_history=True,
                             report_key=resume_entry.key, video_id=resume_entry.video_id,
                             lang=lang))
            return
        sections = missing  # compute only what the stored report lacks

    def _build_request(provider: str) -> SummaryRequest:
        return SummaryRequest(
            url=url,
            settings=dataclasses.replace(settings, provider=provider,
                                         model=key_models.get(provider) or settings.model),
            lang=lang,
            output_language=output_lang,
            sections=tuple(sections),
            size=spec.size,
            questions=spec.questions,
            analysis_dimensions=spec.analysis,
            think=spec.think,
        )

    def _check_history(providers: list[str]) -> tuple | None:
        for candidate in providers:
            stored = stored_report(history_store, _build_request(candidate))
            if stored is not None:
                entry, report = stored
                emit(events.history(entry))
                emit(events.done(report, model=entry.model, from_history=True,
                                 report_key=entry.key, video_id=entry.video_id,
                                 lang=lang))
                return (entry, report)

    # The resume above already served (or reduced to the missing) the stored
    # report: its key is explicit, so the keyed history check does not run.
    if not spec.report_key:
        if not (spec.refresh_report or spec.refresh):
            found = _check_history(DISCOVERY_PROVIDERS if is_auto else [settings.provider])
            if found is not None:
                _log.info("history hit: serving stored report (no LLM) key=%s", found[0].key)
                return
        else:
            _log.info("refresh set: skipping history (report=%s source=%s)",
                      spec.refresh_report, spec.refresh_source)

    # 14q: a rerun that changed only the questions.  The sections do not depend
    # on the questions — they are answered from the transcript — so a stored
    # report of the same request with other questions already holds every
    # section this run would compute.  Reuse it and answer only the questions
    # (user, 2026-12-06).
    sibling: tuple[HistoryEntry, Report] | None = None
    sibling_provider: str = ""
    if not spec.report_key and not (spec.refresh_report or spec.refresh):
        for provider in (DISCOVERY_PROVIDERS if is_auto else [settings.provider]):
            found_sibling = stored_report_with_other_questions(history_store, _build_request(provider))
            if found_sibling is not None:
                sibling, sibling_provider = found_sibling, provider
                break

    if sibling is not None and not spec.questions:
        # The questions were removed: every section is reused, nothing to
        # answer — no model, no YouTube.
        entry, old = sibling
        merged = dataclasses.replace(old, questions=())
        reuse_request = _build_request(sibling_provider)
        remember(history_store, reuse_request, merged, model=entry.model)
        _log.info("questions removed: reused stored report key=%s", entry.key)
        emit(events.notice("Reused the stored report — the questions were removed."))
        emit(events.done(merged, model=entry.model, from_history=False,
                         report_key=reuse_request.key(), video_id=entry.video_id,
                         lang=lang))
        return

    if is_auto:
        found = discover()
        _log.info("discovered: provider=%s model=%s base=%s max_chars=%s",
                  found.provider, found.model, found.base_url, found.max_chars)
        if found.note:
            emit(events.notice(found.note))
        from_settings = dataclasses.replace(settings, provider=found.provider, model=found.model, api_base=found.base_url)
        max_chars = found.max_chars
        # 49: explicitly load a downloaded model when discovered.
        if found.loads:
            try:
                _llm = make_llm(found.provider, found.base_url, found.model,
                                api_key="", timeout=30.0)
                try:
                    _llm.load_model(found.model)  # type: ignore[attr-defined]
                except AttributeError:
                    pass  # provider doesn't support explicit load (e.g. Ollama)
                finally:
                    _llm.close()
            except Exception:
                pass  # load failure: the pipeline will fail with a better error
    else:
        from_settings = settings
        from skim_this.api import server_max_chars
        max_chars = server_max_chars(settings.api_base)

    request = _build_request(from_settings.provider)
    on_hit: "Callable[[str], None]" = lambda kind: emit(events.cache(kind))
    fetch_metadata, fetch_transcript = youtube_fetchers(data_dir, refresh=(spec.refresh_source or spec.refresh), on_hit=on_hit)

    _content: object | None = None
    _current_stage: str | None = None

    def _on_stage_start(stage: str, detail: Any = None) -> None:
        nonlocal _current_stage
        _current_stage = stage
        _log.info("stage start: %s %s", stage, "" if detail is None else detail)
        emit(events.stage_start(stage, detail))

    def _on_stage_end(stage: str, detail: Any, result: Any = None, usage: Any = None, elapsed: float = 0.0) -> None:
        _log.info("stage end: %s (%.1fs)%s", stage, elapsed,
                  f" tokens={usage.completion_tokens}" if usage is not None else "")
        # 2026-12-13 (Área 32 follow-up): the analysis result rides the
        # event — the page draws the cards when the stage lands, before
        # the questions stream (what is seen follows the request order).
        # The other stages deliver their results through their own events.
        emit(events.stage_end(stage, detail, elapsed,
                              result=result if stage == "analysis" else None))

    def _on_metadata(content: object) -> None:
        nonlocal _content
        _content = content
        emit(events.metadata(content))

    def _on_transcript(t: object | None) -> None:
        emit(events.transcript(t))

    def _on_token(text: str) -> None:
        stage = _current_stage or "summary"
        emit(events.token(stage, text))

    def _on_notice(text: str) -> None:
        emit(events.notice(text))

    chapters_emitted = [False]

    # Prototype (2026-12-12, thumb-skeleton): chapter frames are generated
    # while the run is still going — the chapters are known as soon as the
    # chapters stage fires its events, and the low-quality download is I/O
    # that does not compete with the LLM.  Timestamps use the same 30-second
    # buckets the chapter cards request (app.js: the href carries whole
    # seconds from url_at, bucketed at t/30).  Buckets already scheduled are
    # skipped, so the partial and the final chapters event (and the post-run
    # fallback) do not re-run ffmpeg for the same frame.
    _thumb_buckets: set[int] = set()
    _thumb_lock = threading.Lock()

    def _schedule_thumbs(chapters_list: list) -> None:
        if _content is None or not chapters_list:
            return
        from . import chapter_thumbnails as _ct
        from . import video_fetch as _vf
        vid = _content.video_id
        buckets: list[int] = []
        with _thumb_lock:
            for ch in chapters_list:
                bucket = int(ch.start // 30) * 30
                if bucket not in _thumb_buckets:
                    _thumb_buckets.add(bucket)
                    buckets.append(bucket)
        if not buckets:
            return

        def _gen() -> None:
            try:
                _vf.ensure_video(vid, f"https://www.youtube.com/watch?v={vid}",
                                 cache_dir)
            except Exception:  # pylint: disable=broad-exception-caught
                pass  # silent: the cooldown prevents retry storms
            for bucket in buckets:
                try:
                    _ct.generate_thumbnail(vid, bucket, cache_dir)
                except Exception:  # pylint: disable=broad-exception-caught
                    pass  # missing ffmpeg, no cached video, etc.

        threading.Thread(target=_gen, daemon=True, name="thumb-gen").start()

    def _on_chapters(chapters_list: list) -> None:
        # The chapters stage finished mid-run (all groups and retries): emit
        # now so the Chapters tab fills while the run continues (user,
        # 2026-12-02: waiting on the analysis showed no chapter summaries).
        # The post-run emit is suppressed by this flag — the done event
        # carries the same list via the report.
        if _content is None:
            return
        chapters_emitted[0] = True
        _schedule_thumbs(chapters_list)
        emit(events.chapters(chapters_list, _content))

    def _on_chapters_partial(chapters_list: list) -> None:
        # 2026-12-12: progressive fill — every finished chapter group (or
        # detected part) sends the chapters so far; the Chapters tab grows
        # live instead of appearing only when the stage ends.  The flag is
        # left alone: the final on_chapters still emits and suppresses the
        # post-run duplicate.
        if _content is None:
            return
        _schedule_thumbs(chapters_list)
        emit(events.chapters(chapters_list, _content))

    # 14q: a questions-only reuse computes nothing but the questions — the
    # stored report's sections are reused, so the pipeline runs with no
    # sections and no analysis dimensions.
    run_sections: tuple[str, ...] = tuple(sections)
    run_analysis: list[str] | None = list(spec.analysis) if spec.analysis else None
    if sibling is not None:
        run_sections = ()
        run_analysis = None

    llm = start_llm(from_settings, think=spec.think, make=make_llm, cancel=cancel)
    partial_holder: dict = {}
    try:
        report, usage = pipeline_run(
            url,
            llm=llm,
            lang=lang,
            output_language=output_lang,
            sections=run_sections,
            size=spec.size,
            on_llm_token=_on_token,
            on_metadata=_on_metadata,
            on_transcript=_on_transcript,
            on_stage_start=_on_stage_start,
            on_stage_end=_on_stage_end,
            on_chapters=_on_chapters,
            on_chapters_partial=_on_chapters_partial,
            fetch_metadata=fetch_metadata,
            fetch_transcript=fetch_transcript,
            on_notice=_on_notice,
            max_chars=max_chars,
            streaming=True,
            cancel=cancel,
            questions=list(spec.questions) if spec.questions else None,
            analysis_dimensions=run_analysis,
            partial_holder=partial_holder,
        )
    except Cancelled:
        # Stop: keep and display whatever was gathered so far (the partial
        # report), instead of discarding the whole run.  When nothing was
        # gathered yet (a stop before any section finished) emit the plain
        # "cancelled" terminal event.  A partial with finished sections is
        # kept in the history (merged into the resumed report, or stored
        # under the gathered sections' key) so a later request can compute
        # only what is missing.
        partial = partial_holder.get("report")
        gathered: list[str] = []
        if partial is not None:
            gathered = [n for n, ok in (
                ("summary", partial.summary is not None),
                ("keypoints", partial.keypoints is not None),
                ("chapters", bool(partial.chapters)),
                ("questions", bool(partial.questions)),
                ("analysis", partial.analysis is not None),
            ) if ok]
        if partial is None or (not gathered and resume_entry is None):
            _log.info("run stopped before any section: nothing to preserve")
            emit(events.cancelled())
            return
        if not gathered:
            # A resume that produced nothing new: keep the stored report as-is.
            _log.info("resume stopped with nothing new: keeping the stored report")
            emit(events.notice("Stopped — the report is unchanged."))
            emit(events.done(resume_report, model=resume_entry.model, from_history=True,
                             report_key=resume_entry.key, video_id=resume_entry.video_id,
                             cancelled=True, lang=lang))
            return
        if resume_entry is not None:
            # The run started from a stored report: the finished sections join
            # it (same key) instead of being saved as a separate fragment.
            merged = _merge_into(history_store, resume_entry, resume_report, partial, gathered)
            _log.info("resume stopped: merged %s into %s", gathered, resume_entry.key)
            emit(events.notice("Stopped — showing the sections gathered so far."))
            emit(events.done(merged, model=resume_entry.model or resolved_model(llm, None),
                             from_history=False, report_key=resume_entry.key,
                             video_id=merged.content.video_id, cancelled=True, lang=lang))
            return
        # A plain run: store the partial under the gathered sections' key
        # (the request's questions are not part of that key: the partial may
        # answer only some of them, and a rerun with questions recomputes).
        partial_request = dataclasses.replace(request, sections=tuple(gathered), questions=())
        remember(history_store, partial_request, partial, model=resolved_model(llm, None))
        _log.info("run stopped: partial stored (sections=%s) key=%s",
                  gathered, partial_request.key()[:16])
        emit(events.notice("Stopped — showing the sections gathered so far."))
        emit(events.done(partial, model=resolved_model(llm, None), from_history=False,
                         report_key=partial_request.key(), video_id=partial.content.video_id,
                         cancelled=True, lang=lang))
        return

    if sibling is not None:
        # 14q: the questions-only reuse — the stored report's sections join the
        # freshly answered questions; the stored transcript and content stay.
        entry, old = sibling
        report = dataclasses.replace(old, questions=report.questions)
        _log.info("questions changed: reused stored report key=%s, answered %d question(s)",
                  entry.key, len(report.questions))
        emit(events.notice("Reused the stored report's sections — only the questions were answered."))

    if "chapters" in sections and _content is not None:
        if hasattr(report, "chapters") and report.chapters:
            # The chapters stage always fires on_chapters when it runs, so the
            # event was already sent mid-run: this is a defensive fallback
            # only (a path that computes chapters without firing the hook).
            if not chapters_emitted[0]:
                emit(events.chapters(report.chapters, _content))
            # 51 web / prototype (2026-12-12, thumb-skeleton): the frames are
            # normally generated mid-run, from the chapters events; the bucket
            # set makes this fallback a no-op when they fired.
            _schedule_thumbs(report.chapters)

    if resume_entry is not None:
        # A resume: the freshly computed sections join the stored report under
        # the same key (the stored report grows; it is not replaced by a
        # fragment).  The merged report goes out with the original key, so the
        # client keeps one report, not two.
        final = _merge_into(history_store, resume_entry, resume_report, report, sections)
        _log.info("resume: merged %s into %s", sections, resume_entry.key)
        emit(events.done(final, model=resume_entry.model or resolved_model(llm, None),
                         from_history=False, report_key=resume_entry.key,
                         video_id=final.content.video_id, lang=lang))
    else:
        remember(history_store, request, report, model=resolved_model(llm, None))
        emit(events.done(report, model=resolved_model(llm, None), from_history=False,
                         report_key=request.key(), video_id=report.content.video_id,
                         lang=lang))


def run_chat(spec: "ChatSpec", emit: "Callable[[dict], None]", cancel: "threading.Event",
             *, data_dir: "str | Path | None" = None,
             env: "dict[str, str] | None" = None) -> None:
    """Answer a follow-up question via the LLM (chat mode).

    Finds the stored report by *video_id*, slices the transcript
    (full or by chapter if *chapter_index* is given), runs a single
    LLM question, and emits streaming *chat_token* events followed by
    a *chat_done* terminal event.  A storage problem emits
    ``error("Report not found.")``.

    Free-form chat: when *spec.conversation* is provided (no video_id
    or report_key), the LLM answers the last user message in the
    conversation, and after the first question the session is saved to
    history with an LLM-generated title.
    """
    from skim_this.history import _generate_chat_title
    from skim_this.config import context_tokens
    from skim_this.digest import DIGEST_MAX_CHARS, rolling_digest, valid_digest
    from skim_this.llm.budget import fit_transcript
    from skim_this.llm.__init__ import _answer_with_usage
    from skim_this.llm.budget import (chat_context_chars, fit_chat_history,
                                      fit_chat_messages)
    from skim_this.tasks import system_prompt

    saved = load(settings_path(data_dir))
    settings = effective(saved, env=env)
    output_lang = resolve_language_name(spec.lang) if spec.lang else "English"
    history_store = open_history(data_dir)

    # ── Free-form chat (no video_id, no report_key) ──────────────────────
    if not spec.video_id and not spec.report_key and spec.conversation:
        # Detect the question's language for chat responses.
        detected_lang = _detect_question_language(spec.question)
        chat_lang = (
            resolve_language_name(detected_lang)
            if detected_lang
            else output_lang
        )

        llm = start_llm(settings, think=False, make=make_llm, cancel=cancel)

        # A stopped run aborts the stream at the next token: the wrapper
        # raises Cancelled, the client closes the LLM connection and the
        # job ends as "cancelled" (2026-12-12: the chat's stop button did
        # nothing — the answer kept streaming and the still-running job
        # blocked the next question with a 409).
        if cancel.is_set():
            raise Cancelled()

        def _stream_token(token: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            emit(events.chat_token(token))

        # Save at send time (2026-12-12, user request): the user's message
        # lands in history immediately — an interrupted answer still leaves
        # the conversation there.  The post-answer save refreshes the same
        # row under the session key.  This happens before any model wait:
        # a slow or failed build never delays the save.
        if spec.chat_session:
            fresh = history_store.entry(spec.chat_session) is None
            history_store.save_chat(
                spec.conversation,
                _generate_chat_title(spec.conversation, env=env) if fresh else "",
                model=resolved_model(llm, None),
                provider=settings.provider,
                key=spec.chat_session,
            )

        try:
            # Bound what goes to the model (2026-12-12): the stored
            # conversation keeps every message, the request keeps the most
            # recent ones that fit the context — oldest dropped first.
            # With the context unknown, a bounded recent tail (no notice).
            # ``context_length`` blocks until the session builds, so this
            # lives inside the try: a build failure ends as an error event.
            reserve = getattr(getattr(llm, "_config", None), "max_tokens", 4096)
            if not isinstance(reserve, int) or reserve <= 0:
                reserve = 4096
            ctx_chars = chat_context_chars(llm, reserve, context_tokens(env))
            msgs = [(m.get("role", "user"), m.get("text", ""))
                    for m in spec.conversation if m.get("text")]

            # Rolling digest (Área 33, Fase D): dropped messages are not
            # lost — the dropped interval is summarised internally (never
            # shown to the user) and sent as "earlier conversation".
            # Incremental (only the newly dropped interval is summarised,
            # folded into the previous text), cached on the session row;
            # a failing summary falls back to the plain drop + notice.
            session_key = spec.chat_session or None
            digest = (history_store.chat_digest(session_key)
                      if session_key else None)
            probe, _ = fit_chat_messages(ctx_chars, msgs)
            drop_count = len(msgs) - len(probe)
            digested_ok = drop_count == 0
            new_digest = digest
            if (drop_count > 0 and ctx_chars is not None
                    and ctx_chars > DIGEST_MAX_CHARS):
                new_digest, digested_ok = rolling_digest(
                    llm, chat_lang, digest,
                    [f"{role}: {text}" for role, text in msgs], drop_count)
            reserve_chars = (len(new_digest["text"])
                             if digested_ok and new_digest else 0)
            kept, notice = fit_chat_messages(ctx_chars, msgs,
                                             reserve_chars=reserve_chars)
            final_drop = len(msgs) - len(kept)
            silent = drop_count if digested_ok else 0
            if notice and not (digested_ok
                               and notice.startswith("Earlier messages were dropped")
                               and final_drop <= silent):
                emit(events.notice(notice))

            # Build a system prompt for free-form chat.  Without an explicit
            # language instruction the small models drift between the question's
            # language and others (user saw Japanese answers on a Portuguese
            # chat, 2026-12-07) — so the instruction always goes in, as the
            # system message the chat template honours.  The digest (when up
            # to date) rides in the same system message.
            system_content = system_prompt(chat_lang)
            if digested_ok and new_digest:
                system_content += ("\n\nSummary of earlier conversation:\n"
                                   + str(new_digest["text"]))
            chat_messages: list[dict[str, str]] = [
                {"role": "system", "content": system_content},
            ]
            for role, text in kept:
                chat_messages.append({"role": role, "content": text})

            # Free-form chat: the multi-turn message list goes through
            # complete_chat (the Llm protocol's chat surface); tokens
            # stream to the page as they arrive.
            answer = llm.complete_chat(
                chat_messages,
                on_token=_stream_token,
            )
            emit(events.chat_done(spec.question, answer))

            # Determine if this is the first question (no prior assistant messages).
            user_msgs = [m for m in spec.conversation if m.get("role") == "user"]
            is_first = len(user_msgs) == 1

            # The page holds a stable session key for every question of a
            # free-form session (2026-12-12: the conversation saves at every
            # change, so the entry updates in place — one row per session,
            # not one per question).  Without a session key the legacy path
            # saves the first question only, under the content-hash key.
            # (session_key was computed in the fit above.)

            if session_key:
                fresh = history_store.entry(session_key) is None
                title = (_generate_chat_title(spec.conversation, env=env)
                         if fresh else "")
                key = history_store.save_chat(
                    spec.conversation + [{"role": "assistant", "text": answer}],
                    title,
                    model=resolved_model(llm, None),
                    provider=settings.provider,
                    key=session_key,
                    digest=new_digest if digested_ok else None,
                )
                if key:
                    emit(events.chat_done(spec.question, answer, chat_key=key))
            elif is_first:
                # Generate title from the first question.
                title = _generate_chat_title(
                    spec.conversation,
                    env=env,
                )
                # Save to history.
                key = history_store.save_chat(
                    spec.conversation + [{"role": "assistant", "text": answer}],
                    title,
                    model=resolved_model(llm, None),
                    provider=settings.provider,
                )
                if key:
                    emit(events.chat_done(spec.question, answer, chat_key=key))
        except Cancelled:
            # Stop: propagate — the job ends with its ``cancelled``
            # terminal instead of an error (user, 2026-12-10).
            raise
        except Exception as exc:
            emit(events.error(events.error_message(exc)))
        finally:
            llm.close()
        return

    # ── Report-based chat (video_id or report_key) ───────────────────────
    # Detect the question's language for chat responses.  If the question
    # is in a different language, use that instead of the report's
    # output_language (task 12).
    detected_lang = _detect_question_language(spec.question)

    # Find the stored report by video_id (legacy) or report_key (task 11).
    stored = None
    if spec.video_id:
        for entry in history_store.entries(limit=None):
            if entry.video_id == spec.video_id:
                report = history_store.get(entry.key)
                if report is not None:
                    stored = (entry, report)
                    break
    # Task 11: report_key → find report by its full history key (kind:sha256).
    if stored is None and spec.report_key:
        entry = history_store.entry(spec.report_key)
        if entry is None and ":" in spec.report_key:
            # Backward compat: try stripping the kind prefix.
            hash_part = spec.report_key.rsplit(":", 1)[1]
            entry = history_store.entry(hash_part)
        if entry is not None:
            report = history_store.get(spec.report_key)
            if report is not None:
                stored = (entry, report)

    if stored is None:
        emit(events.error("Report not found."))
        return

    entry, report = stored

    # Use the detected question language when the detector recognises it;
    # otherwise the stored report's own language — the chat lives in the
    # report's context, and without an instruction matching it the small
    # models drift (user saw Japanese answers on a Portuguese report,
    # 2026-12-07); otherwise the request's language, then English.
    stored_lang = (entry.output_language or entry.lang or "").strip()
    chat_lang = (
        resolve_language_name(detected_lang)
        if detected_lang
        else (resolve_language_name(stored_lang) if stored_lang else output_lang)
    )

    # Build the transcript text.  If a chapter index was given,
    # slice the transcript lines to that chapter's range.
    transcript_text = ""
    if report.transcript is not None:
        lines = report.transcript.lines
        if spec.chapter_index is not None and report.chapters:
            chapters = sorted(report.chapters, key=lambda c: c.start)
            ci = spec.chapter_index - 1  # convert 1-based to 0-based
            if 0 <= ci < len(chapters):
                ch = chapters[ci]
                lines = [t for t in lines if ch.start <= t.start < ch.end]
        transcript_text = "\n".join(t.text for t in lines)

    llm = start_llm(settings, think=False, make=make_llm, cancel=cancel)
    try:
        content = report.content
        # 2026-12-11: the pace figure the card and the chart show goes into
        # the chat context, so an answer about pacing starts from the same
        # number the report displays (from the stored analysis, else the
        # transcript's own average).
        facts: list[str] = []
        wpm = None
        stored_rhythm = (report.analysis or {}).get("rhythm") if isinstance(report.analysis, dict) else None
        if isinstance(stored_rhythm, dict):
            candidate = stored_rhythm.get("words_per_minute")
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                wpm = candidate
        if wpm is None and report.transcript is not None:
            from skim_this.render import average_pace
            wpm = average_pace(report.transcript.lines, report.content.duration)
        if wpm:
            facts.append(
                "The transcript speaks at about " + str(round(wpm)) +
                " words per minute overall — the figure the report's "
                "pace chart shows."
            )
        # 2026-12-12 (user report: the chat ignored the previous question):
        # earlier turns go into the prompt — the most recent pairs that fit
        # the model context, oldest dropped first.  The stored conversation
        # keeps everything; only what is sent is bounded.
        reserve = getattr(getattr(llm, "_config", None), "max_tokens", 4096)
        if not isinstance(reserve, int) or reserve <= 0:
            reserve = 4096
        ctx_chars = chat_context_chars(llm, reserve, context_tokens(env))
        history_pairs = [
            (str(p.get("question", "")), str(p.get("answer", "")))
            for p in (report.conversation_history or [])
            if isinstance(p, dict) and (p.get("question") or p.get("answer"))
        ]
        t_chars = len(transcript_text)
        if ctx_chars is not None:
            t_chars = min(t_chars, ctx_chars)

        # Rolling digest (Área 33, Fase D): dropped pairs are not lost —
        # the dropped interval is summarised internally (never shown to
        # the user) and sent as "earlier conversation".  Incremental
        # (only the newly dropped interval is summarised, folded into the
        # previous text), cached on the report row; a failing summary
        # falls back to the plain drop + notice.
        digest = valid_digest(report.chat_digest)
        probe, _ = fit_chat_history(ctx_chars, t_chars, history_pairs)
        drop_count = len(history_pairs) - len(probe)
        digested_ok = drop_count == 0
        new_digest = digest
        if (drop_count > 0 and ctx_chars is not None
                and (ctx_chars - t_chars) > DIGEST_MAX_CHARS):
            new_digest, digested_ok = rolling_digest(
                llm, chat_lang, digest,
                [f"Question: {q}\nAnswer: {a}" for q, a in history_pairs],
                drop_count)
        reserve_chars = (len(new_digest["text"])
                         if digested_ok and new_digest else 0)
        pairs_to_send, notice = fit_chat_history(
            ctx_chars, t_chars, history_pairs, reserve_chars=reserve_chars)
        final_drop = len(history_pairs) - len(pairs_to_send)
        silent = drop_count if digested_ok else 0
        if notice and not (digested_ok
                           and notice.startswith("Earlier conversation was dropped")
                           and final_drop <= silent):
            emit(events.notice(notice))
        q_text, _ = _answer_with_usage(
            llm, content, transcript_text, chat_lang, spec.question,
            on_token=lambda t: emit(events.chat_token(t)),
            budget=ctx_chars,
            previous=pairs_to_send,
            digest=new_digest["text"] if digested_ok and new_digest else None,
            facts=facts,
            cancel=cancel,
        )
        emit(events.chat_done(spec.question, q_text))
        # Task 11: persist conversation pairs in the stored report.
        if spec.report_key:
            pairs = (report.conversation_history or []) + [{"question": spec.question, "answer": q_text}]
            report.conversation_history = pairs
            if digested_ok and new_digest is not None:
                report.chat_digest = new_digest
            history_store.put(entry.key, report, provider=entry.provider, model=entry.model,
                              sections=entry.sections, url=entry.url, lang=entry.lang, size=entry.size,
                              questions=entry.questions, refresh=entry.refresh, think=entry.think,
                              output_language=entry.output_language)
    except Cancelled:
        # Stop: propagate — the job ends with its ``cancelled`` terminal
        # instead of an error (user, 2026-12-10).
        raise
    except Exception as exc:
        emit(events.error(events.error_message(exc)))
    finally:
        llm.close()


def _translation_data(translation: Any) -> dict:
    """The transcript dict shape (the done event's) for the popup."""
    return {
        "language": translation.language,
        "word_count": translation.word_count,
        "text": translation.text,
        "lines": [[line.start, line.text] for line in translation.lines],
    }


def _save_translation(store: Any, entry: Any, report: Any) -> None:
    """Persist the report with its translation (the same put the chat uses)."""
    store.put(entry.key, report, provider=entry.provider, model=entry.model,
              sections=entry.sections, url=entry.url, lang=entry.lang,
              size=entry.size, questions=entry.questions, refresh=entry.refresh,
              think=entry.think, output_language=entry.output_language)


def _same_base_lang(a: "str | None", b: "str | None") -> bool:
    """Same language, ignoring the region: ``"pt-BR"`` == ``"pt"``."""
    if not a or not b:
        return False
    ba = a.strip().lower().replace("_", "-").split("-")[0]
    bb = b.strip().lower().replace("_", "-").split("-")[0]
    return ba == bb


def _translate_description(report: Any, target_code: str, target_name: str,
                           emit: "Callable[[dict], None]", cancel: "threading.Event",
                           history_store: Any, entry: Any, settings: Any) -> None:
    """The description translation (Área 29, the popup's button).

    One model call — a description is free text, not lines, and has no
    tracks.  A stored translation answers immediately (idempotent); the
    result is stored on the report row, so a reopened report has it.  The
    description's own language is not known, so there is no same-language
    guard (unlike the transcript): the button is always offered and the
    model returns what it returns.
    """
    from skim_this.tasks import translate as translate_task

    if report.description_translation:
        emit(events.translate_done(
            {"language": target_code, "text": report.description_translation},
            source="stored", what="description"))
        return

    description = getattr(report.content, "description", None) or ""
    if not description.strip():
        emit(events.error("This report has no description to translate."))
        return

    llm = start_llm(settings, think=False, make=make_llm, cancel=cancel)
    try:
        system = ("You translate video descriptions. Output only the translated "
                  "description — no preamble, no explanations.")
        prompt = translate_task.build_description_prompt(target_name, description)
        reply = llm.complete(system, prompt)
        text = (reply or "").strip()
        if not text:
            emit(events.error("The model returned an empty translation."))
            return
        report.description_translation = text
        _save_translation(history_store, entry, report)
        emit(events.translate_done({"language": target_code, "text": text},
                                   source="model", what="description"))
    except Cancelled:
        # Stop: propagate — the job ends with its ``cancelled`` terminal.
        raise
    except Exception as exc:
        emit(events.error(events.error_message(exc)))
    finally:
        llm.close()


def run_translate(spec: "TranslateSpec", emit: "Callable[[dict], None]", cancel: "threading.Event",
                  *, data_dir: "str | Path | None" = None,
                  env: "dict[str, str] | None" = None) -> None:
    """Translate the report's transcript (Área 29, the popup's button).

    The target is the report's language (``entry.lang`` / ``output_language``);
    the original stays in the video's language.  Order: a translation already
    stored (idempotent re-opens) → a YouTube track for the target language →
    the model, chunk by chunk (numbered lines keep the timestamps; a
    misaligned reply retries once, then fails without changing anything).
    The result is stored on the report row, so a reopened report has it.

    ``spec.what == "description"`` takes the description path instead (one
    model call — a description has no tracks); see ``_translate_description``.
    """
    from skim_this.models import Transcript, TranscriptLine
    from skim_this.tasks import translate as translate_task
    from skim_this.tasks.languages import resolve_language_name
    from skim_this.youtube import fetch_translated

    saved = load(settings_path(data_dir))
    settings = effective(saved, env=env)
    history_store = open_history(data_dir)

    stored = _stored(history_store, spec.report_key)
    if stored is None:
        emit(events.error("Report not found."))
        return
    entry, report = stored

    target_code = (entry.lang or entry.output_language or "en").strip() or "en"
    target_name = resolve_language_name(target_code)

    if spec.what == "description":
        _translate_description(report, target_code, target_name, emit, cancel,
                               history_store, entry, settings)
        return

    # 1) Already translated: idempotent.
    if report.translation is not None and report.translation.lines:
        emit(events.translate_done(_translation_data(report.translation), source="stored"))
        return

    if report.transcript is None or not report.transcript.lines:
        emit(events.error("This report has no transcript to translate."))
        return

    # Same language? Nothing to do (the popup hides the button; this guards).
    if _same_base_lang(report.transcript.language, target_code):
        emit(events.translate_done(None, source="same"))
        return

    # 2) A YouTube track for the target language.
    try:
        track = fetch_translated(report.content, target_code)
    except Exception:
        track = None  # a miss is a miss: the model translates
    if track is not None and track.lines:
        report.translation = track
        _save_translation(history_store, entry, report)
        emit(events.translate_done(_translation_data(track), source="youtube"))
        return

    # 3) The model, chunk by chunk.
    llm = start_llm(settings, think=False, make=make_llm, cancel=cancel)
    try:
        chunks = translate_task.chunk_lines(
            [(t.start, t.text) for t in report.transcript.lines])
        translated: list[TranscriptLine] = []
        system = ("You translate transcripts. Output only the translated "
                  "lines — no preamble, no explanations.")
        for i, chunk in enumerate(chunks, start=1):
            if cancel.is_set():
                raise Cancelled()
            emit(events.translate_progress(i, len(chunks)))
            prompt = translate_task.build_prompt(
                target_name, [text for _, text in chunk])
            got = None
            # One retry: a misaligned reply must not corrupt the timestamps.
            for _attempt in (1, 2):
                reply = llm.complete(system, prompt)
                got = translate_task.parse(reply, len(chunk))
                if got is not None:
                    break
            if got is None:
                emit(events.error(
                    "The translation reply did not align with the transcript — "
                    "nothing was changed. Run it again."))
                return
            translated.extend(TranscriptLine(start, text)
                              for (start, _), text in zip(chunk, got))
        translation = Transcript(language=target_code, lines=translated)
        report.translation = translation
        _save_translation(history_store, entry, report)
        emit(events.translate_done(_translation_data(translation), source="model"))
    except Cancelled:
        # Stop: propagate — the job ends with its ``cancelled`` terminal.
        raise
    except Exception as exc:
        emit(events.error(events.error_message(exc)))
    finally:
        llm.close()


def make_llm(*args: Any, **kwargs: Any) -> Any:
    """Looked up in skim_this.web.jobs at runtime so tests can replace it."""
    from skim_this.llm import make_llm as _default_make
    return _default_make(*args, **kwargs)

if TYPE_CHECKING:
    pass


@dataclass(frozen=True)
class RunSpec:
    url: str
    sections: tuple[str, ...] = field(default=("summary", "keypoints"))
    lang: str | None = None
    size: str = "l"
    questions: tuple[str, ...] = field(default=())
    analysis: tuple[str, ...] = field(default=())
    think: bool = field(default=False)
    refresh: bool = field(default=False)  # legacy: alias of both refresh flags
    refresh_report: bool = field(default=False)  # ignore the stored report
    refresh_source: bool = field(default=False)  # refetch the source (web only)
    source: str = "youtube"  # task 10: "youtube" (default), "text", "webpage"
    report_key: str = ""  # resume a stored report ("Request Chapter Summaries")


@dataclass(frozen=True)
class ChatSpec:
    """A chat (follow-up) request.

    Accepts either ``video_id`` (legacy: finds report by video ID) or
    ``report_key`` (task 11: uses the full history key).  The
    conversation history (pairs of question–answer) is persisted to a
    per-``report_key`` JSON file so it survives across HTTP calls but
    resets on an explicit ``POST /api/chat/reset``.

    Free-form chat: when neither ``video_id`` nor ``report_key`` is
    provided, ``conversation`` is a list of ``{"role":"user"|"assistant",
    "text":...}`` dicts.  With a ``chat_session`` key the page holds
    stable across the session's questions, the entry saves at every
    question (2026-12-12: "saved at all times when anything changes");
    without one, the legacy path saves the first question only.
    """
    video_id: str = ""
    report_key: str = ""  # task 11: report key for chat
    chat_session: str = ""  # free-form: stable session key (chat:…)
    question: str = ""
    lang: str | None = None
    chapter_index: int | None = None  # 1-based index into chapters
    conversation: list[dict[str, str]] | None = None  # free-form chat

    def __post_init__(self) -> None:
        if not self.video_id and not self.report_key:
            object.__setattr__(self, "video_id", "")
            object.__setattr__(self, "report_key", "")


@dataclass(frozen=True)
class TranslateSpec:
    """Área 29: the translation job (the popup's button).

    *report_key* finds the stored report; the target language comes from the
    entry (the language the form picked), the original stays in the video's
    language.  *what* selects the text: ``"transcript"`` (a stored translation
    answers immediately — idempotent; otherwise a YouTube track for the
    target, else the model chunk by chunk) or ``"description"`` (the model,
    in one call — a description has no tracks).  The result is stored on the
    report row, so a reopened report has it.
    """
    report_key: str = ""
    what: str = "transcript"


class Busy(Exception):
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__(job_id)


class Job:
    __slots__ = ("id", "spec", "cancel", "_events", "_terminal", "_finished", "_cond")

    def __init__(self, spec: "RunSpec | ChatSpec") -> None:
        self.id: str = uuid.uuid4().hex
        self.spec: RunSpec = spec
        self.cancel: threading.Event = threading.Event()
        self._events: list[dict] = []
        self._terminal: str | None = None
        self._finished: bool = False
        self._cond: threading.Condition = threading.Condition()

    def emit(self, event: dict) -> None:
        with self._cond:
            if self._terminal is not None:
                return
            self._events.append(event)
            evt_type = event.get("type", "")
            if evt_type in events.TERMINAL:
                self._terminal = evt_type
                self._finished = True
            self._cond.notify_all()
        # Log outside the lock.  Token events are skipped (too verbose);
        # their count is visible in the stage_end record instead.
        if evt_type != "token":
            _log.debug("job %s event: %s", self.id[:8], evt_type)

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def events(self) -> list[dict]:
        with self._cond:
            return list(self._events)

    def stream(self, after: int = -1, *, heartbeat: float = 15.0):
        # A negative *after* always means "from the first event": every stream
        # (a reloaded page, a second tab) gets the whole run so far.
        if after < 0:
            after = -1
        while True:
            # Collect whatever is new under the lock, then yield outside it:
            # a reader suspended at a yield must never hold the job's lock.
            with self._cond:
                pending: list[tuple[int, dict] | None] = []
                next_idx = after + 1
                while next_idx < len(self._events):
                    event = self._events[next_idx]
                    pending.append((next_idx, event))
                    next_idx += 1
                    if event.get("type") in events.TERMINAL:
                        break
                if not pending and not self._finished:
                    elapsed_before = time.monotonic()
                    self._cond.wait(timeout=heartbeat)
                    if time.monotonic() - elapsed_before >= heartbeat:
                        pending.append(None)  # a heartbeat; yielded outside the lock
            for item in pending:
                if item is None:
                    yield None
                    continue
                after = item[0]
                yield (item[0], item[1])
                if item[1].get("type") in events.TERMINAL:
                    return
            if self._finished and after + 1 >= len(self._events):
                return


class JobManager:
    def __init__(self, *, runner: Callable | None = None, keep: int = 10) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._current: Job | None = None
        self._jobs: dict[str, Job] = {}
        self._runner = runner
        self._keep = keep
        self._data_dir: str | Path | None = None
        self._cache_dir: str | Path | None = None
        self._env: dict[str, str] | None = None

    @property
    def current(self) -> Job | None:
        """The last job started (not cleared when finished; read-only)."""
        with self._lock:
            return self._current

    def start(self, spec: "RunSpec | ChatSpec") -> Job:
        with self._lock:
            if self._current is not None and not self._current.finished:
                raise Busy(self._current.id)
            # Clean up old jobs (only the last *keep* are kept)
            ids = list(self._jobs.keys())
            while len(ids) >= self._keep:
                self._jobs.pop(ids.pop(0), None)
            job = Job(spec)
            self._jobs[job.id] = job
            self._current = job
            # The request's own parameters go here: lang is what a "I asked
            # for X and got Y" report needs first (user, 2026-12-06); a chat
            # carries different fields, so it gets its own line.
            if isinstance(spec, ChatSpec):
                question = (spec.question or "").strip()
                if len(question) > 80:
                    question = question[:80] + "…"
                _log.info("job started %s chat question=%r lang=%s chapter_index=%s "
                          "report_key=%s video_id=%s",
                          job.id[:8], question, spec.lang, spec.chapter_index,
                          spec.report_key or None, spec.video_id or None)
            elif isinstance(spec, TranslateSpec):
                _log.info("job started %s translate report_key=%s",
                          job.id[:8], spec.report_key or None)
            else:
                _log.info("job started %s source=%s url=%s sections=%s lang=%s size=%s "
                          "think=%s refresh_report=%s refresh_source=%s report_key=%s",
                          job.id[:8], getattr(spec, "source", "?"),
                          getattr(spec, "url", "?"), list(getattr(spec, "sections", ())),
                          getattr(spec, "lang", None), getattr(spec, "size", None),
                          getattr(spec, "think", False),
                          getattr(spec, "refresh_report", False),
                          getattr(spec, "refresh_source", False),
                          getattr(spec, "report_key", "") or None)
            thread = threading.Thread(
                target=self._run_wrapper,
                args=(job,),
                daemon=True,
            )
            thread.start()
            return job

    def _run_wrapper(self, job: Job) -> None:
        runner = self._runner
        if runner is None:
            from skim_this.web.jobs import run_summary as default_runner

            # The real run_summary always takes the keyword arguments; it runs
            # exactly once, whatever its exceptions (a TypeError included) are.
            def _try(spec: "RunSpec | ChatSpec", emit: "Callable[[dict], None]",
                     cancel: "threading.Event") -> None:
                if isinstance(spec, ChatSpec):
                    from skim_this.web.jobs import run_chat as chat_runner
                    chat_runner(spec, emit, cancel, data_dir=self._data_dir, env=self._env)
                elif isinstance(spec, TranslateSpec):
                    from skim_this.web.jobs import run_translate as translate_runner
                    translate_runner(spec, emit, cancel, data_dir=self._data_dir,
                                     env=self._env)
                else:
                    default_runner(spec, emit, cancel, data_dir=self._data_dir,
                                   cache_dir=self._cache_dir, env=self._env)
        else:
            _try = lambda s, e, c: runner(s, e, c)
        _log.debug("run begin %s", job.id[:8])
        try:
            _try(job.spec, job.emit, job.cancel)
        except Cancelled:
            _log.info("job cancelled %s", job.id[:8])
            job.emit(events.cancelled())
        except Exception as exc:
            _log.exception("job failed %s: %s", job.id[:8], exc)
            job.emit(events.error(events.error_message(exc)))
        else:
            if job._terminal is None:
                _log.error("job ended without a result %s", job.id[:8])
                job.emit(events.error("The run ended without a result."))
        _log.info("run end %s terminal=%s", job.id[:8], job._terminal)
        with self._lock:
            ids = list(self._jobs.keys())
            while len(ids) >= self._keep:
                self._jobs.pop(ids.pop(0), None)

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            _log.info("cancel requested for unknown job %s", job_id[:8])
            return False
        job.cancel.set()
        _log.info("cancel requested %s (finished=%s)", job_id[:8], job.finished)
        return True

    def _configure(self, data_dir: str | Path | None, cache_dir: str | Path | None,
                   env: dict[str, str] | None) -> None:
        self._data_dir = data_dir
        self._cache_dir = cache_dir
        self._env = env
