"""Markdown renderer.

Moved from ``_render_markdown`` in ``skim_this.cli`` (lines 491–554).
Only imports the standard library and ``skim_this.models``.
"""

from __future__ import annotations

from skim_this.models import Report, Content

from .common import (
    analysis_lines,
    chapter_count,
    chapters_heading,
    format_duration,
    format_length,
    format_timestamp,
    format_upload_date,
    sanitize,
)


def to_markdown(report: Report, sections: tuple[str, ...]) -> str:
    """Build a Markdown output string."""
    parts: list[str] = []
    v = report.content

    parts.append(f"# {sanitize(v.title)}")
    md_parts = [f"**{sanitize(v.channel)}**", format_duration(v.duration)]
    if v.chapters:
        md_parts.append(chapter_count(len(v.chapters)))
    if v.upload_date:
        ud = v.upload_date
        if len(ud) == 8 and ud.isdigit():
            ud = format_upload_date(ud)
        md_parts.append(sanitize(ud))
    md_parts.append(f"[{v.video_id}](https://youtube.com/watch?v={v.video_id})")
    parts.append(" · ".join(md_parts))
    parts.append("")

    if report.transcript:
        parts.append(
            f"*{report.transcript.word_count} words* "
            f"({report.transcript.language})"
        )
    if "transcript" in sections:
        parts.append("## Transcript")
        parts.append("")
        if report.transcript:
            parts.append(sanitize(report.transcript.text))
        else:
            parts.append("*(no transcript available)*")
        parts.append("")

    if "summary" in sections and report.summary:
        parts.append("## Summary")
        parts.append("")
        parts.append(sanitize(report.summary))
        parts.append("")

    if "keypoints" in sections and report.keypoints:
        parts.append("## Key Points")
        parts.append("")
        for kp in report.keypoints:
            parts.append(f"- {sanitize(kp)}")
        parts.append("")

    if "chapters" in sections and report.chapters is not None:
        header = f"## {chapters_heading(report.chapters)}"
        parts.append(header)
        parts.append("")
        v = report.content
        if report.chapters:
            for ch in report.chapters:
                url = v.url_at(ch.start)
                # 6b: same shape as the terminal — "Translated (original) —
                # 2m10" when there is a translation.
                dur = format_length(ch.end - ch.start)
                if ch.translated_title:
                    title = f"{sanitize(ch.translated_title)} ({sanitize(ch.title)}) — {dur}"
                else:
                    title = f"{sanitize(ch.title)} ({dur})"
                line = f"- **[{format_timestamp(ch.start)}]({url})** {title}"
                if ch.summary:
                    line += "  "  # markdown line break
                    parts.append(line)
                    parts.append(f"  {sanitize(ch.summary)}")
                else:
                    parts.append(line)
        else:
            parts.append("*No chapters in this video.*")
        parts.append("")

    if report.questions:
        parts.append("## Questions")
        parts.append("")
        for q_entry in report.questions:
            q = q_entry.get("question", "")
            a = q_entry.get("answer", "")
            parts.append(f"### {sanitize(q)}")
            parts.append("")
            if a:
                parts.append(sanitize(a))
                parts.append("")

    # ── Analysis rendering (markdown) ────────────────────────────
    if report.analysis:
        parts.append("## Analysis")
        parts.append("")
        for line in analysis_lines(report.analysis):
            parts.append(f"- {sanitize(line)}")
        parts.append("")

    return "\n".join(parts)
