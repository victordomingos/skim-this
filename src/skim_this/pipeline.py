"""Pipeline: orchestrates metadata, transcript, and LLM steps.

~150 lines, readable in one screen. Inject fake fetchers for tests.
"""

from __future__ import annotations

import dataclasses
from typing import Callable

import threading

from skim_this.llm.base import Cancelled, Llm, LlmError, LlmUsage as _LlmUsage
from skim_this.llm.base import is_context_error
from skim_this.models import Chapter, ChapterSummary, Report, Transcript, Content
from skim_this.youtube import (
    NoTranscriptError,
    fetch_metadata as _default_fetch_metadata,
    fetch_transcript as _default_fetch_transcript,
)

from .llm import (
    _answer_with_usage,
    _combined_with_usage,
    _keypoints_with_usage,
    _notes_with_usage,
    _chapters_with_usage,
    _chapter_with_usage,
    _detect_with_usage,
    _condense_with_usage,
    _summarize_with_usage,
    _analyze_with_usage,
    _translate_title_with_usage,
)
from .llm.budget import cut_notice, fit_transcript, split_notice, transcript_budget
from .tasks.languages import resolve_language_name, same_language
from .tasks.notes import join_notes, group_notes
from .tasks.chapters import chapter_block, group_chapters, parse, parse_single
from .tasks.title import parse as parse_title
from .tasks.detect import (
    parse as _detect_parse,
    parse_time as _detect_parse_time,
    timed_parts,
    to_summaries,
)
from .tasks.parts import MAX_PARTS, MIN_PART_CHARS, lines_by_chapter, split_chapters, split_lines

import time as _time


def reply_notices(label: str, usage: _LlmUsage) -> list[str]:
    """The notices for the reply of *label*, when it was cut.

    When ``usage.repeating``, the reply started repeating itself and was
    cut (the client trimmed the loop).  When ``usage.truncated``, the
    reply stopped at the reply limit, with the completion tokens and the
    reasoning share (left out when the share is 0); ``--max-tokens``
    raises the limit.  The repeating notice comes first; ``[]`` when
    neither flag is set.  Pure: no I/O, nothing raises.
    """
    notices: list[str] = []
    if usage.repeating:
        notices.append(f"The reply for {label} started repeating itself and was cut.")
    if usage.truncated:
        reasoning = (
            f", {usage.reasoning_tokens} of them reasoning"
            if usage.reasoning_tokens
            else ""
        )
        notices.append(
            f"The reply for {label} stopped at the reply limit "
            f"({usage.completion_tokens} tokens{reasoning}); --max-tokens raises it."
        )
    return notices


def run(
    url: str,
    *,
    llm: Llm | None = None,
    lang: str | None = None,
    output_language: str = "English",
    sections: tuple[str, ...] = ("summary", "keypoints"),
    on_llm_start: Callable[[str], None] = lambda _: None,
    on_llm_token: Callable[[str], None] = lambda _: None,
    on_model_wait: Callable[[], object] = lambda: None,
    on_metadata: Callable[[Content], None] = lambda _: None,
    on_transcript: Callable[[Transcript | None], None] = lambda _: None,
    on_stage_start: Callable[[str, tuple[int, str] | None], None] = lambda s, d: None,
    on_stage_end: Callable[[str, tuple[int, str] | None, object, _LlmUsage | None, float], None] = lambda s, d, r, u, e: None,
    fetch_metadata: Callable[[str], Content] = _default_fetch_metadata,
    fetch_transcript: Callable[[Content, str | None], Transcript] = (
        _default_fetch_transcript
    ),
    size: str = "l",
    max_chars: int | None = None,
    on_notice: Callable[[str], None] = lambda _: None,
    on_chapters: Callable[[list[ChapterSummary]], None] = lambda _: None,
    on_chapters_partial: Callable[[list[ChapterSummary]], None] = lambda _: None,
    questions: list[str] | None = None,
    analysis_dimensions: list[str] | None = None,
    clock: Callable[[], float] = _time.monotonic,
    combine: str = "auto",
    streaming: bool = False,
    on_prompt: Callable[[str, str, str], None] = lambda *a, **kw: None,
    on_debug: Callable[[str], None] = lambda *a, **kw: None,
    cancel: threading.Event | None = None,
    partial_holder: "dict | None" = None,
) -> tuple[Report, dict[str, _LlmUsage]]:
    """Fetch metadata and transcript, optionally summarize via LLM.

    *on_llm_start(label)* is called before each LLM section.
    *on_llm_token(token)* is called as tokens stream in (may be empty).

    *size* controls the verbosity of summary/keypoints (xs|s|m|l|xl).
    Default is ``"l"`` (current behaviour).

    *max_chars* limits transcript characters sent to the LLM.
    ``0`` means no limit.  When ``None`` (default) the model's
    context is used (via ``llm.context_length()`` for LM Studio).

    *on_notice(msg)* is called once when the transcript is truncated
    to fit the budget, or split into parts instead of being cut, or
    when a notes group could not be condensed and was kept as written,
    or when a chapter summaries request failed for a group of chapters,
    or when the plain-text retry of one chapter failed, or once when some
    chapters are left without a summary, or when a
    section-detection request failed for a part of a chapterless video,
    or once when no usable section could be detected, or for every LLM
    reply that was cut (it stopped at the reply limit, or it started
    repeating itself and was cut) — see :func:`reply_notices` for the
    texts and labels.

    *on_chapters(chapters)* is called once with the chapter summary list
    (``Report.chapters``) as soon as it is known, right after the chapter
    requests finish and before the questions; only when ``"chapters"`` is
    in ``sections`` (``[]`` when the video has no chapters).  For a video
    without YouTube chapters the sections are detected from the transcript
    (``source="detected"``): detection reuses the ``"chapters"`` stage with
    detail ``(index, total)`` and the ``"chapters_N"`` usage keys, one
    request per part of the timed transcript.

    *on_chapters_partial(chapters)* is called after every chapter group
    (and every single-chapter retry, and every detected part) with the
    chapters summarized so far, in chapter order — the web UI replaces its
    Chapters-tab list each time, so the tab fills live instead of appearing
    only when the stage ends.  The CLI ignores it (default: no-op).

    *on_metadata(content)* is called right after metadata is fetched,
    before the transcript is fetched.

    *on_transcript(transcript_or_none)* is called right after the
    transcript fetch (``None`` when there is no transcript).

    *on_stage_start(stage, detail)* is called before each LLM stage.
    *stage* is one of ``"fetch"``, ``"part"``, ``"summary"``,
    ``"keypoints"``, ``"combined"``, ``"chapters"``, ``"question"``,
    ``"analysis"``, ``"condense"``.  ``"part"`` detail is ``(index, total)``
    where *index* starts at 1; ``"condense"`` detail is ``(index, total)``
    where *index* starts at 1; ``"chapters"`` detail is ``(index, total)``
    where *index* starts at 1; ``"question"`` detail is
    ``(index, question_text)`` where *index* also starts at 1; ``None`` for
    every other stage.

    *on_stage_end(stage, detail, result, usage, elapsed)* is called
    after each stage.  *result* is what the stage produced (text for
    summary, list for keypoints, the pair for combined, the answer
    for question, the parsed dict for analysis, ``None`` for fetch).
    *usage* is the stage's ``LlmUsage``, or ``None`` for fetch.
    *elapsed* is in seconds, measured with the *clock* argument.

    *on_prompt(label, system, prompt)* is called with the label,
    system prompt text, and full prompt text for every LLM helper
    that supported the former ``--debug`` flag.  Pass a callback from
    the CLI to print the block the same way ``--debug`` did; a GUI
    can show its own way instead.  Defaults to a no-op.

    *on_debug(message)* is called when the combined call's JSON
    response cannot be parsed and falls back to 2 separate calls.
    Defaults to a no-op.

    *cancel*, when a ``threading.Event``, stops the run as soon as
    the event is set.  The run raises ``skim_this.llm.base.Cancelled``:
    before fetching metadata, after metadata (before the transcript),
    right after the transcript, before each LLM stage, and while
    waiting for a lazy session that loads in the background.
    Without *cancel* nothing changes.

    *clock* defaults to ``time.monotonic``.  Inject ``_Clock`` in
    tests to get deterministic elapsed times.

    *combine* (``"auto"``, ``"always"``, ``"never"``): controls
    whether the summary and keypoints are requested in a single
    combined LLM call.  ``"auto"`` (default) uses the combined
    call when both sections are requested *and* ``streaming`` is
    false; ``"always"`` always combines (falls back to two calls
    if the JSON reply cannot be parsed); ``"never"`` always uses
    two separate calls.  Any other value raises ``ValueError``.

    *streaming* (``bool``, default ``False``): when true the
    terminal streams text while it is written, which means two
    separate calls are needed so the text can stream readably.

    Returns ``(Report, usage_dict)`` where *usage_dict* maps
    section names (``"part_N"``, ``"condense_N"``, ``"summary"``,
    ``"keypoints"``, ``"combined"``, ``"chapters_N"``, ``"question_N"``,
    ``"analysis"``) to their ``LlmUsage``.
    """
    if combine not in ("auto", "always", "never"):
        raise ValueError(
            f"combine must be 'auto', 'always', or 'never', got {combine!r}"
        )

    def _check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    t_fetch_start = clock()

    _check_cancel()
    content = fetch_metadata(url)
    on_metadata(content)
    _check_cancel()

    # Transcript (may be None if unavailable — we fall back to title+desc)
    transcript: Transcript | None = None
    transcript_text = ""
    try:
        transcript = fetch_transcript(content, lang)
        transcript_text = transcript.text
    except NoTranscriptError:
        pass  # fallback below uses title + description

    on_transcript(transcript)
    _check_cancel()

    elapsed_fetch = clock() - t_fetch_start
    on_stage_end("fetch", None, None, None, elapsed_fetch)

    # Source text: transcript if available, else title + description
    source_text = transcript_text or (
        f"{content.title}\n\n{content.description}"
    )

    # Compute budget when there's an LLM and at least one LLM call will be
    # made — this now includes questions, so "-s questions" still cuts the
    # transcript when --max-chars is set.
    budget: int | None = None
    if llm and (
        "summary" in sections
        or "keypoints" in sections
        or "chapters" in sections
        or questions
        or analysis_dimensions
    ):
        on_model_wait()
        # If the LLM is still loading and we have a cancel,
        # poll the session until it is ready, cancelling if the
        # cancel event is set while we wait.
        if cancel is not None:
            ready = getattr(llm, "ready", None)
            llm_wait = getattr(llm, "wait", None)
            # ready is a property (bool), wait is a method
            if llm_wait is not None and (
                callable(llm_wait)
                and (ready is None or ready is False)
            ):
                while True:
                    if llm_wait(0.1):
                        break
                    _check_cancel()
                _check_cancel()
        budget = transcript_budget(llm, max_chars)

    # A long transcript is split into parts (one notes request per part)
    # instead of cut — only with a real transcript, when the run asks for a
    # summary, key points or questions, and when splitting stays within the
    # limits (tiny budgets would mean hundreds of tiny parts).
    parts: list[str] = []
    use_parts = False
    if (
        llm is not None
        and transcript is not None
        and budget is not None
        and len(source_text) > budget
        and budget >= MIN_PART_CHARS
        and ("summary" in sections or "keypoints" in sections or questions)
    ):
        parts = split_chapters(transcript.lines, content.chapters, budget)
        use_parts = len(parts) <= MAX_PARTS

    # Emit one notice when the text does not fit: a split notice, or the cut
    # notice — never both.
    if budget is not None and len(source_text) > budget:
        on_notice(
            split_notice(len(parts), len(source_text), budget)
            if use_parts
            else cut_notice(budget, len(source_text))
        )

    # Truncated transcript for LLM calls (the analysis always uses it).
    truncated = fit_transcript(source_text, budget)

    usage: dict[str, _LlmUsage] = {}

    # ── Title translation (silent): when the transcript language differs
    # from the requested output language, translate the title so the web
    # header can show "Title: …" above the channel line.  Runs before any
    # part/condense/summary request so the call order stays predictable.
    _translated_title: str | None = None
    if llm and transcript is not None:
        _trans_lang = transcript.language  # code or None
        if not same_language(_trans_lang, output_language):
            _check_cancel()
            try:
                _reply, _title_usage = _translate_title_with_usage(
                    llm, content.title, output_language,
                    cancel=cancel,
                )
                _translated_title = parse_title(_reply)
                if _translated_title:
                    usage["title"] = _title_usage
            except LlmError:
                pass  # the title stays as the model's original

    # Section results, initialised to ``None`` so a cancelled run can build a
    # partial ``Report`` from whatever has finished so far (``partial_holder``).
    summary_text: str | None = None
    keypoints_text: list[str] | None = None
    chapters_result: list[ChapterSummary] | None = None
    question_results: list[dict[str, str]] | None = None
    analysis_result: dict[str, object] | None = None

    def _store_partial() -> None:
        """Snapshot the sections gathered so far into *partial_holder*."""
        if partial_holder is not None:
            partial_holder["report"] = Report(
                content=content,
                transcript=transcript,
                summary=summary_text,
                keypoints=keypoints_text,
                questions=question_results,
                analysis=analysis_result,
                chapters=chapters_result,
            )

    want_summary = "summary" in sections
    want_keypoints = "keypoints" in sections
    both = want_summary and want_keypoints

    # ── Parts: one notes request per part of the long transcript ──
    final_text = truncated  # the cut text, used when there are no parts
    if use_parts:
        part_notes: list[str] = []
        first_error: LlmError | None = None
        total_parts = len(parts)
        for index, part in enumerate(parts, start=1):
            _check_cancel()
            on_stage_start("part", (index, total_parts))
            t_part = clock()
            # 1 failed request, no tokens, until the request succeeds.
            part_usage = _LlmUsage()
            notes_text: str | None = None
            left_out_error: LlmError | None = None
            try:
                notes_text, part_usage = _notes_with_usage(
                    llm, content, part, index, total_parts,
                    resolve_language_name(transcript.language),
                    on_start=on_llm_start,
                    on_prompt=on_prompt,
                    cancel=cancel,
                )
            except LlmError as exc:
                left_out_error = exc
                # Context error → try splitting the part into halves
                if is_context_error(exc):
                    _check_cancel()
                    halves = split_lines([part], len(part) // 2 + 1)
                    # The failed request counts as 1; the halves add more.
                    part_usage = _LlmUsage(request_count=1)
                    halves_ok: list[str] = []
                    all_halves_ok: bool = True
                    for half in halves:
                        _check_cancel()
                        try:
                            h_text, h_usage = _notes_with_usage(
                                llm, content, half, index, total_parts,
                                resolve_language_name(transcript.language),
                                on_start=on_llm_start,
                                on_prompt=on_prompt,
                                cancel=cancel,
                            )
                            halves_ok.append(h_text.strip())
                            part_usage.prompt_tokens += h_usage.prompt_tokens
                            part_usage.completion_tokens += h_usage.completion_tokens
                            part_usage.total_tokens += h_usage.total_tokens
                            part_usage.reasoning_tokens += h_usage.reasoning_tokens
                            part_usage.request_count += h_usage.request_count
                            # A flag set in either half is set for the part.
                            part_usage.truncated = part_usage.truncated or h_usage.truncated
                            part_usage.repeating = part_usage.repeating or h_usage.repeating
                        except LlmError as half_exc:
                            # A failed half leaves the part out; do not
                            # request the remaining halves.  The failed
                            # request still counts; it has no tokens.
                            part_usage.request_count += 1
                            left_out_error = half_exc
                            all_halves_ok = False
                            break
                    if all_halves_ok:
                        notes_text = "\n".join(halves_ok)
            if notes_text is not None:
                usage[f"part_{index}"] = part_usage
                elapsed = clock() - t_part
                on_stage_end("part", (index, total_parts), notes_text,
                             part_usage, elapsed)
                for notice in reply_notices(f"part {index} of {total_parts}", part_usage):
                    on_notice(notice)
                part_notes.append(notes_text)
            else:
                # The part (or a failed half) is left out.
                if first_error is None:
                    first_error = left_out_error
                on_notice(f"Part {index} of {total_parts} was left out: {left_out_error}")
                usage[f"part_{index}"] = part_usage
                elapsed = clock() - t_part
                on_stage_end("part", (index, total_parts), "(part left out)",
                             part_usage, elapsed)
                part_notes.append("(part left out)")
        if part_notes and all(n == "(part left out)" for n in part_notes) and first_error is not None:
            raise first_error
        final_text = join_notes(part_notes)

        # Condense: when joined notes exceed the budget, group and condense.
        if llm and len(final_text) > budget:
            condensed_groups = group_notes(part_notes, budget)
            condensed_texts: list[str] = []
            for g_index, g_text in enumerate(condensed_groups, start=1):
                _check_cancel()
                on_stage_start("condense", (g_index, len(condensed_groups)))
                t_cond = clock()
                try:
                    condensed, usage[f"condense_{g_index}"] = _condense_with_usage(
                        llm, content, g_text, g_index, len(condensed_groups),
                        resolve_language_name(transcript.language),
                        on_start=on_llm_start,
                        on_prompt=on_prompt,
                        cancel=cancel,
                    )
                except LlmError as exc:
                    on_notice(f"Notes group {g_index} of {len(condensed_groups)} were kept as written: {exc}")
                    usage[f"condense_{g_index}"] = _LlmUsage()
                    condensed = g_text
                elapsed = clock() - t_cond
                on_stage_end("condense", (g_index, len(condensed_groups)), condensed,
                             usage[f"condense_{g_index}"], elapsed)
                for notice in reply_notices(
                    f"notes group {g_index} of {len(condensed_groups)}",
                    usage[f"condense_{g_index}"],
                ):
                    on_notice(notice)
                condensed_texts.append(condensed)
            final_text = join_notes(condensed_texts)

    # Decide whether to combine: only when both summary and keypoints
    # are requested, and combine allows it (auto+not streaming, or always).
    _auto_combines = (
        combine in ("auto", "always")
        and not streaming
    )
    _always_combines = combine == "always"
    _should_combine = (
        llm
        and both
        and (_auto_combines or _always_combines)
    )

    if llm and _should_combine:
        # ── Combined call (single) ──────────────────────────────────
        _check_cancel()
        on_stage_start("combined", None)
        t1 = clock()
        summary_text, keypoints_text, translated_title, combined_usage = _combined_with_usage(
            llm, content, final_text, output_language,
            on_start=on_llm_start,
            on_token=on_llm_token,
            size=size,
            on_prompt=on_prompt,
            on_debug=on_debug,
            budget=budget,
            cancel=cancel,
        )
        elapsed = clock() - t1
        on_stage_end("combined", None, (summary_text, keypoints_text), combined_usage, elapsed)
        for notice in reply_notices("the summary and key points", combined_usage):
            on_notice(notice)
        usage["combined"] = combined_usage
        # Store translated title on the content object (frontend picks it up).
        # Content is frozen: use dataclasses.replace and rebind.
        if translated_title:
            content = dataclasses.replace(content, translated_title=translated_title)
    else:
        # ── Separate calls ──────────────────────────────────────────
        summary_text = None
        keypoints_text = None

        if llm and want_summary:
            _check_cancel()
            on_stage_start("summary", None)
            t1 = clock()
            summary_text, usage["summary"] = _summarize_with_usage(
                llm, content, final_text, output_language,
                on_start=on_llm_start, on_token=on_llm_token, size=size,
                budget=budget,
                on_prompt=on_prompt,
                cancel=cancel,
            )
            elapsed = clock() - t1
            on_stage_end("summary", None, summary_text, usage["summary"], elapsed)
            for notice in reply_notices("the summary", usage["summary"]):
                on_notice(notice)

        if llm and want_keypoints:
            _check_cancel()
            on_stage_start("keypoints", None)
            t0 = clock()
            keypoints_text, usage["keypoints"] = _keypoints_with_usage(
                llm, content, final_text, output_language,
                on_start=on_llm_start, on_token=on_llm_token, size=size,
                budget=budget,
                on_prompt=on_prompt,
                cancel=cancel,
            )
            elapsed = clock() - t0
            on_stage_end("keypoints", None, keypoints_text, usage["keypoints"], elapsed)
            for notice in reply_notices("the key points", usage["keypoints"]):
                on_notice(notice)

    _store_partial()

    # ── Chapters (after summary + keypoints, before questions) ──
    if "chapters" in sections:
        chapters: list[Chapter] = sorted(content.chapters, key=lambda c: c.start)
        summaries: dict[int, tuple[str, str | None]] = {}
        if llm is not None and transcript is not None and chapters:
            # Each chapter's caption text: lines normalized (inner whitespace
            # runs to one space, empty lines skipped) and joined with one
            # space, then cut to the budget.
            texts: list[str] = []
            for chapter_lines in lines_by_chapter(transcript.lines, chapters):
                normalized = [" ".join(line.split()) for line in chapter_lines]
                texts.append(
                    fit_transcript(" ".join(t for t in normalized if t), budget)
                )
            blocks = [
                chapter_block(i, c.title, c.start, c.end, t)
                for i, (c, t) in enumerate(zip(chapters, texts), start=1)
            ]
            groups = (
                group_chapters(blocks, budget)
                if budget
                else [list(range(1, len(blocks) + 1))]
            )

            def _emit_partial() -> None:
                # 2026-12-12: progressive fill — the chapters summarized so
                # far, in chapter order; jobs emits a chapters event per
                # call and the web tab replaces its list.
                on_chapters_partial([
                    ChapterSummary(
                        c.start, c.end, c.title, summaries[i][0], "youtube",
                        summaries[i][1] if summaries[i][1] != c.title else None,
                    )
                    for i, c in enumerate(chapters, start=1)
                    if i in summaries
                ])

            answered: set[int] = set()
            for i, group in enumerate(groups, start=1):
                _check_cancel()
                on_stage_start("chapters", (i, len(groups)))
                t_ch = clock()
                reply: str | None = None
                try:
                    reply, usage[f"chapters_{i}"] = _chapters_with_usage(
                        llm, content, [blocks[j - 1] for j in group], output_language,
                        on_start=on_llm_start,
                        on_prompt=on_prompt,
                        cancel=cancel,
                    )
                except LlmError as exc:
                    on_notice(
                        f"Chapter summaries failed for group {i} of {len(groups)}: {exc}"
                    )
                    # One failed request, no tokens.
                    usage[f"chapters_{i}"] = _LlmUsage()
                if reply is not None:
                    summaries.update(parse(reply, group))
                    # The group answered (even if unreadable): its chapters
                    # may be retried one by one below.
                    answered.update(group)
                elapsed = clock() - t_ch
                on_stage_end(
                    "chapters", (i, len(groups)),
                    None if reply is None
                    else {j: (summaries[j][0] if j in summaries else "") for j in group},
                    usage[f"chapters_{i}"], elapsed,
                )
                for notice in reply_notices(
                    f"chapter group {i} of {len(groups)}", usage[f"chapters_{i}"]
                ):
                    on_notice(notice)
                _emit_partial()
            # 30e: each chapter left without a summary by a cut group reply
            # gets one plain-text request of its own, in chapter order.
            # Chapters whose group request failed are not retried.
            retry = [i for i in range(1, len(chapters) + 1)
                     if i not in summaries and i in answered]
            for k, i in enumerate(retry, start=1):
                _check_cancel()
                on_stage_start("chapter", (k, len(retry)))
                t_ch = clock()
                reply: str | None = None
                result: str | None = None
                try:
                    reply, usage[f"chapters_retry_{i}"] = _chapter_with_usage(
                        llm, content, blocks[i - 1], output_language,
                        on_start=on_llm_start,
                        on_prompt=on_prompt,
                        cancel=cancel,
                    )
                except LlmError as exc:
                    on_notice(f"Chapter {i} could not be summarized: {exc}")
                    # One failed request, no tokens; no more retries.
                    usage[f"chapters_retry_{i}"] = _LlmUsage()
                else:
                    result = parse_single(reply)
                    if result:
                        summaries[i] = (result, None)  # no translation for the fallback
                elapsed = clock() - t_ch
                on_stage_end("chapter", (k, len(retry)), result,
                             usage[f"chapters_retry_{i}"], elapsed)
                for notice in reply_notices(
                    f"chapter {i}", usage[f"chapters_retry_{i}"]
                ):
                    on_notice(notice)
                _emit_partial()
                if result is None:
                    break
            missing = sum(1 for i in range(1, len(chapters) + 1) if i not in summaries)
            if missing:
                on_notice(f"{missing} of {len(chapters)} chapters got no summary.")
            chapters_result = [
                ChapterSummary(
                    c.start, c.end, c.title,
                    summaries[i][0] if i in summaries else "",
                    "youtube",
                    # A "translation" identical to the original adds nothing
                    # (the model was asked to omit it, but not always obeyed).
                    summaries[i][1] if i in summaries and summaries[i][1] != c.title else None,
                )
                for i, c in enumerate(chapters, start=1)
            ]
        elif llm is not None and transcript is not None:
            # No YouTube chapters: the model detects the sections from the
            # transcript, one request per part of the timed text (a single
            # part when there is no budget).  Each part's bounds are its
            # first mark and the next part's first mark; the last part ends
            # at the video duration, with no upper bound when the duration
            # is 0 or missing.
            detected_parts = timed_parts(transcript.lines, budget)
            n_parts = len(detected_parts)
            first_marks = [
                float(_detect_parse_time(part.split("]", 1)[0] + "]") or 0.0)
                for part in detected_parts
            ]
            detected_items: list[tuple[float, str, str]] = []
            for i, part in enumerate(detected_parts, start=1):
                _check_cancel()
                on_stage_start("chapters", (i, n_parts))
                t_det = clock()
                lower = 0.0 if i == 1 else first_marks[i - 1]
                upper = first_marks[i] if i < n_parts else (content.duration or None)
                reply: str | None = None
                items: list[tuple[float, str, str]] = []
                try:
                    reply, usage[f"chapters_{i}"] = _detect_with_usage(
                        llm, content, part, i, n_parts, output_language,
                        on_start=on_llm_start,
                        on_prompt=on_prompt,
                        cancel=cancel,
                    )
                except LlmError as exc:
                    on_notice(
                        f"Section detection failed for part {i} of {n_parts}: {exc}"
                    )
                    # One failed request, no tokens.
                    usage[f"chapters_{i}"] = _LlmUsage()
                if reply is not None:
                    items = _detect_parse(reply, lower=lower, upper=upper)
                    detected_items.extend(items)
                elapsed = clock() - t_det
                on_stage_end(
                    "chapters", (i, n_parts),
                    items, usage[f"chapters_{i}"], elapsed,
                )
                for notice in reply_notices(
                    f"section detection part {i} of {n_parts}", usage[f"chapters_{i}"]
                ):
                    on_notice(notice)
                # 2026-12-12: progressive fill for detected sections too.
                on_chapters_partial(to_summaries(detected_items, content.duration))
            chapters_result = to_summaries(detected_items, content.duration)
            if not chapters_result:
                on_notice("No sections could be detected.")
        else:
            # No LLM session or no transcript: no summary request, and no
            # detection (there is nothing to detect from).  The YouTube
            # chapters keep their titles with empty summaries; a video
            # without chapters gives [].
            chapters_result = [
                ChapterSummary(c.start, c.end, c.title, "", "youtube")
                for c in chapters
            ]
        on_chapters(chapters_result)
    _store_partial()

    # ── Analysis (after summary + keypoints, before questions) ───
    # 2026-12-12 (user): the request order matches the tab order —
    # Summary | Chapters | Analysis | Chat — so the analysis goes first
    # and the questions (chat) are the last request.
    if llm and analysis_dimensions:
        _check_cancel()
        on_stage_start("analysis", None)
        t_analysis = clock()
        analysis_result, usage["analysis"] = _analyze_with_usage(
            llm, content, truncated, output_language,
            analysis_dimensions,
            on_start=on_llm_start,
            on_token=None,  # analysis is machine JSON: streamed inside, never shown to on_llm_token
            budget=budget,
            transcript=transcript,  # WPM from transcript object
            on_prompt=on_prompt,
            cancel=cancel,
        )
        elapsed = clock() - t_analysis
        on_stage_end("analysis", None, analysis_result, usage["analysis"], elapsed)
        for notice in reply_notices("the analysis", usage["analysis"]):
            on_notice(notice)
        # A (user, 2026-12-12): when the analysis reply — even after the
        # local salvage and the corrected re-ask — held no valid
        # dimension, say so: every card stays "No disponible." and
        # silence would read as a rendering bug.
        if analysis_result is None or not any(
                v is not None for v in analysis_result.values()):
            on_notice(
                "The analysis reply was not valid JSON — the analysis cards "
                "stay empty. Run it again to ask the model once more."
            )
        _store_partial()

    # ── Questions (last: chat is the final request — user, 2026-12-12) ──
    if llm and questions:
        question_results = []
        for idx, q in enumerate(questions, start=1):
            _check_cancel()
            on_stage_start("question", (idx, q))
            t_q = clock()
            q_text, q_usage = _answer_with_usage(
                llm, content, final_text, output_language, q,
                on_start=on_llm_start, on_token=on_llm_token,
                budget=budget, question_num=idx,
                on_prompt=on_prompt,
                cancel=cancel,
            )
            elapsed = clock() - t_q
            on_stage_end("question", (idx, q), q_text, q_usage, elapsed)
            for notice in reply_notices(f"question {idx}", q_usage):
                on_notice(notice)
            question_results.append({"question": q, "answer": q_text})
            usage[f"question_{idx}"] = q_usage
            _store_partial()

    # Apply the silent title translation (if any) to the content before
    # building the final Report.  Content is frozen: use replace + rebind.
    if _translated_title:
        content = dataclasses.replace(content, translated_title=_translated_title)

    return Report(
        content=content,
        transcript=transcript,
        summary=summary_text,
        keypoints=keypoints_text,
        questions=question_results,
        analysis=analysis_result,
        chapters=chapters_result,
    ), usage
