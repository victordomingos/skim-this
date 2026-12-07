"""Pure building blocks to detect sections in a video without chapters.

Item 26's pipeline asks the model to detect the sections of a video that has
no chapters, shown as "Sections (detected)".  This module provides the pure
pieces that pipeline uses: the transcript text with sparse time marks
``[mm:ss]`` (:func:`timed_parts`), packed into parts that fit a character
budget for long transcripts; the prompt for one such request
(:func:`build_prompt`); the parser for the model's JSON reply
(:func:`parse_time`, :func:`parse`); and the conversion of the parsed
entries to ``ChapterSummary`` objects (:func:`to_summaries`).  It does no
I/O: no LLM client, no CLI, no network.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from skim_this.models import ChapterSummary, TranscriptLine
from skim_this.render.common import format_timestamp
from skim_this.tasks.replies import complete_objects, extract_json_object

# The minimum number of sections to ask for, for a whole transcript.
MIN_SECTIONS = 3
# The maximum number of sections to ask for, for a whole transcript or a part.
MAX_SECTIONS = 8
# A time mark goes before the first line at least this many seconds after the
# previous mark (the marks follow the lines, not the clock).
MARK_EVERY = 60.0


def timed_parts(lines: Sequence[TranscriptLine], budget: int | None, every: float = MARK_EVERY) -> list[str]:
    """Build the transcript text with sparse time marks, packed into parts.

    Each line's text is normalised (inner whitespace runs become one space)
    and empty lines are skipped; the remaining texts are joined with one
    space.  A mark ``[{format_timestamp(start)}]``, followed by a space, goes
    before the first line, and before the first line whose start is at least
    *every* seconds after the previous mark; the marks follow the lines, not
    the clock.

    With a *budget*, the lines are packed greedily into parts of at most
    *budget* characters, cut only between lines; every part starts with a
    mark: the first line of a new part gets one even when less than *every*
    seconds have passed, and that mark counts as the previous mark from then
    on.  A single line longer than the budget is a part on its own.  A
    ``None`` budget gives one part; no lines gives ``[]``; a budget of 0 or
    less raises ``ValueError``.
    """
    if budget is not None and budget <= 0:
        raise ValueError(f"budget must be positive or None, got {budget!r}")

    starts: list[float] = []
    texts: list[str] = []
    for line in lines:
        text = " ".join(line.text.split())
        if text:
            starts.append(line.start)
            texts.append(text)
    if not texts:
        return []

    parts: list[str] = []
    current: list[str] = []  # segments of the part being built
    length = 0  # the part's length, once joined with one space
    mark_pos = -1  # index of the last line that got a mark

    def flush() -> None:
        nonlocal current, length
        if current:
            parts.append(" ".join(current))
            current, length = [], 0

    if budget is None:
        # One part: a mark every `every` seconds or more, following the lines.
        for i, (text, start) in enumerate(zip(texts, starts)):
            if mark_pos == -1 or start >= starts[mark_pos] + every:
                current.append(f"[{format_timestamp(start)}] {text}")
                mark_pos = i
            else:
                current.append(text)
        flush()
        return parts

    for i, (text, start) in enumerate(zip(texts, starts)):
        marked = f"[{format_timestamp(start)}] {text}"
        if len(text) > budget:
            # Longer than the budget: a part on its own, never cut.
            flush()
            parts.append(marked)
            mark_pos = i
            continue
        if not current:
            # First line of a part: always a mark, even before `every`.
            current.append(marked)
            length = len(marked)
            mark_pos = i
            continue
        if start >= starts[mark_pos] + every:
            # Needs a mark; it must fit in the current part, else a new part.
            if length + 1 + len(marked) <= budget:
                current.append(marked)
                length += 1 + len(marked)
            else:
                flush()
                current.append(marked)
                length = len(marked)
            mark_pos = i
            continue
        if length + 1 + len(text) <= budget:
            current.append(text)
            length += 1 + len(text)
        else:
            # Doesn't fit; the new part's first line gets a mark anyway.
            flush()
            current.append(marked)
            length = len(marked)
            mark_pos = i
    flush()
    return parts


def build_prompt(*, language: str, title: str, description: str, text: str, index: int, total: int) -> str:
    """Build the prompt asking for the sections of a transcript, or of one part.

    For a whole transcript (``total == 1``) the prompt presents the video
    transcript and asks for between ``MIN_SECTIONS`` and ``MAX_SECTIONS``
    sections; otherwise it presents part *index* of *total* and asks for
    between 1 and ``MAX_SECTIONS``.  It explains that marks like ``[mm:ss]``
    show when the speech that follows starts, asks for sections by topic, in
    order, each with the start time taken from the marks, a short title and
    a summary of at most 2 sentences in *language*, and for only a JSON
    object holding one entry per section, shown with ``json.dumps``.  Then
    come the title line (verbatim, f-strings only) and the description line
    (trimmed to 300 characters, left out when blank), and finally a blank
    line and the text, which ends the prompt.
    """
    example = json.dumps({"sections": [{"start": "mm:ss", "title": "…", "summary": "…"}]}, ensure_ascii=False)
    if total == 1:
        scope = "You are given the transcript of a video."
        count = f"between {MIN_SECTIONS} and {MAX_SECTIONS}"
    else:
        scope = f"You are given part {index} of {total} of a video transcript."
        count = f"between 1 and {MAX_SECTIONS}"
    header: list[str] = [
        scope,
        "Marks like [mm:ss] show when the speech that follows starts.",
        f"Identify {count} sections by topic, in order.",
        f"For each section, take the start time from the marks, and give a short title and a summary of at most 2 sentences, in {language}.",
        f"Return only a JSON object shaped like {example}.",
        f"Title: {title}",
    ]
    desc = description.strip()[:300]
    if desc:
        header.append(f"Description: {desc}")
    return "\n".join(header) + "\n\n" + text


def parse_time(value: object) -> float | None:
    """Parse a start time into seconds, or ``None`` when it is unusable.

    Accepts ``"mm:ss"`` (minutes may pass 59, seconds may not),
    ``"h:mm:ss"`` (minutes and seconds under 60), or a non-negative int or
    float of seconds.  Surrounding spaces and square brackets are allowed
    (``"[03:00]"``).  A bool, ``None``, a negative number or any other text
    gives ``None``.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if value < 0:
            return None
        return float(value)
    if not isinstance(value, str):
        return None
    parts = value.strip().strip("[]").strip().split(":")
    if len(parts) not in (2, 3):
        return None
    if any(not part.isascii() or not part.isdigit() for part in parts):
        return None
    nums = [int(part) for part in parts]
    if len(nums) == 2:
        minutes, seconds = nums
        if seconds >= 60:
            return None
        return minutes * 60 + seconds
    hours, minutes, seconds = nums
    if minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def parse(reply: str, *, lower: float = 0.0, upper: float | None = None) -> list[tuple[float, str, str]]:
    """Parse the model reply into ``(start, title, summary)`` entries.

    The JSON object is found with :func:`extract_json_object`.  A reply whose
    object has a ``sections`` list is read as before; a reply whose object has
    a ``sections`` key that is not a list gives ``[]``.  Otherwise — no object
    at all, or an object without that key (a reply cut off mid-list: the
    object found is only the first inner entry) — the entries are taken from
    :func:`complete_objects`, so a cut reply keeps the complete entries it
    holds.  An entry is kept when it is an object with a start readable by
    :func:`parse_time` in ``[lower, upper)`` (no upper: no limit) and a
    non-empty string title (stripped); the summary is the stripped string,
    or ``""`` when missing or not a string.  The first entry for a given
    start wins.  The result is sorted by start and has at most
    ``MAX_SECTIONS`` entries.  Nothing here raises.
    """
    try:
        data = extract_json_object(reply)
        if data is None or "sections" not in data:
            entries = complete_objects(reply)
        else:
            sections = data["sections"]
            if not isinstance(sections, list):
                return []
            entries = sections
        found: dict[float, tuple[str, str]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            start = parse_time(entry.get("start"))
            if start is None or start < lower or (upper is not None and start >= upper):
                continue
            title = entry.get("title")
            if not isinstance(title, str):
                continue
            title = title.strip()
            if not title or start in found:
                continue
            summary = entry.get("summary")
            summary = summary.strip() if isinstance(summary, str) else ""
            found[start] = (title, summary)
    except Exception:
        return []
    return [(start, title, summary) for start, (title, summary) in sorted(found.items())][:MAX_SECTIONS]


def to_summaries(items: Sequence[tuple[float, str, str]], duration: float | None) -> list[ChapterSummary]:
    """Convert parsed entries into ``ChapterSummary`` objects.

    The *items* are ``(start, title, summary)``.  They are sorted by start;
    consecutive items with the same title (ignoring case) are merged: the
    first start and title are kept, and the non-empty summaries are joined
    with one space.  The first section starts at 0.0; each section ends
    where the next one starts; the last one ends at *duration*, or at its
    own start when the duration is 0 or missing.  ``source`` is
    ``"detected"``; no items gives ``[]``.
    """
    if not items:
        return []
    merged: list[tuple[float, str, list[str]]] = []
    for start, title, summary in sorted(items, key=lambda item: item[0]):
        if merged and merged[-1][1].lower() == title.lower():
            prev_start, prev_title, prev_summaries = merged[-1]
            merged[-1] = (prev_start, prev_title, [*prev_summaries, summary])
        else:
            merged.append((start, title, [summary]))
    result: list[ChapterSummary] = []
    for i, (start, title, summaries) in enumerate(merged):
        s = 0.0 if i == 0 else start
        if i + 1 < len(merged):
            e = merged[i + 1][0]
        elif duration:
            e = float(duration)
        else:
            e = s
        result.append(ChapterSummary(s, e, title, " ".join(s for s in summaries if s), "detected"))
    return result
