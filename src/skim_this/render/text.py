"""Terminal/plain-text renderer.

Moved from ``_render_terminal`` in ``skim_this.cli`` (lines 418–488).
Only imports the standard library and ``skim_this.models``.

The ``layout`` function builds styled lines; the text inside each
``Line`` is plain (sanitised only — no ``rich.markup.escape``).
Escaping happens in ``cli.py`` when wrapping text in Rich markup.
"""

from __future__ import annotations

from skim_this.models import ChapterSummary, Report, Content

from .common import (
    Line,
    analysis_lines,
    chapter_count,
    chapters_heading,
    format_duration,
    format_length,
    format_timestamp,
    format_upload_date,
    sanitize,
)


def chapter_section(chapters: list[ChapterSummary], content: Content | None = None) -> list[Line]:
    """Build the terminal chapter section.

    Returns a blank line, the bold header padded to 36 characters,
    one line per chapter (timestamp + title, summary when present), or
    the ``No chapters`` message for an empty list.

    When *video* is provided, each chapter title line carries a link to
    the video at its start time; the heading, summary lines, and the
    ``No chapters`` line have no link.
    """
    lines: list[Line] = []
    lines.append(Line("", ""))
    heading = chapters_heading(chapters)
    header_text = f"── {heading} "
    if len(header_text) < 36:
        header_text += "─" * (36 - len(header_text))
    lines.append(Line("bold", header_text))
    if chapters:
        for ch in chapters:
            link: str | None = None
            if content is not None:
                link = content.url_at(ch.start)
            # 6b: a translated title shows "Translated (original) — 2m10";
            # without one, the line keeps its "Title (2m10)" shape.
            dur = format_length(ch.end - ch.start)
            if ch.translated_title:
                title = f"{sanitize(ch.translated_title)} ({sanitize(ch.title)}) — {dur}"
            else:
                title = f"{sanitize(ch.title)} ({dur})"
            lines.append(Line("", f"  {format_timestamp(ch.start)}  {title}", link))
            if ch.summary:
                lines.append(Line("", f"         {sanitize(ch.summary)}"))
    else:
        lines.append(Line("", "  No chapters in this video."))
    return lines


def layout(report: Report, sections: tuple[str, ...]) -> list[Line]:
    """Build the terminal output as a list of styled lines.

    Untrusted text (metadata, LLM output) goes through ``sanitize``.
    Only the fixed parts carry Rich styles.
    """
    lines: list[Line] = []
    v = report.content

    lines.append(Line("bold", sanitize(v.title)))
    parts = [sanitize(v.channel), format_duration(v.duration)]
    if v.chapters:
        parts.append(chapter_count(len(v.chapters)))
    if v.upload_date:
        ud = v.upload_date
        if len(ud) == 8 and ud.isdigit():
            ud = format_upload_date(ud)
        parts.append(sanitize(ud))
    parts.append(f"youtube.com/watch?v={sanitize(v.video_id)}")
    if v.thumbnail_url:
        parts.append(sanitize(v.thumbnail_url))
    lines.append(Line("", " · ".join(parts)))

    if report.transcript:
        lines.append(
            Line(
                "dim",
                f"Transcript: {report.transcript.word_count} words "
                f"({sanitize(report.transcript.language)})",
            )
        )

    if "transcript" in sections and report.transcript:
        lines.append(Line("", ""))
        lines.append(Line("bold", "── Transcript ────────────────────────────"))
        lines.append(Line("", sanitize(report.transcript.text)))

    if "summary" in sections and report.summary:
        lines.append(Line("", ""))
        lines.append(Line("bold", "── Summary ─────────────────────────"))
        lines.append(Line("", sanitize(report.summary)))

    if "keypoints" in sections and report.keypoints:
        lines.append(Line("", ""))
        lines.append(Line("bold", "── Key points ──────────────────────"))
        for kp in report.keypoints:
            lines.append(Line("", f"  \u2022 {sanitize(kp)}"))

    if "chapters" in sections and report.chapters is not None:
        lines.extend(chapter_section(report.chapters, content=report.content))

    if report.questions:
        lines.append(Line("", ""))
        lines.append(Line("bold", "── Questions ─────────────────────────"))
        for q_entry in report.questions:
            q = q_entry.get("question", "")
            a = q_entry.get("answer", "")
            lines.append(Line("", ""))
            lines.append(Line("", f"  ── Q: {sanitize(q)}"))
            lines.append(Line("", ""))
            if a:
                lines.append(Line("", sanitize(a)))
            # Blank line between answer and the next Q (first Q has no
            # preceding answer so no leading blank is needed).
            lines.append(Line("", ""))

    # ── Analysis rendering (plain text).
    if report.analysis:
        lines.append(Line("", ""))
        lines.append(Line("bold", "── Analysis ──────────────────────────"))
        for line in analysis_lines(report.analysis):
            lines.append(Line("", sanitize(line)))

    return lines


def to_text(report: Report, sections: tuple[str, ...]) -> str:
    """Build a plain-text output string (no Rich markup)."""
    return "\n".join(l.text for l in layout(report, sections))
