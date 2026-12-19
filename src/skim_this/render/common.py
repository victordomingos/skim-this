"""Shared helpers for all renderers.

Moved from ``skim_this.cli`` (lines 166–415).  These modules do not
import ``rich``, ``typer`` or ``skim_this.cli``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Union

from skim_this.models import ChapterSummary, Content, Report


# Pre-compiled pattern for C0 (0x00–0x1F + 0x7F) and C1 (0x80–0x9F)
# control characters.  We keep \n (0x0A) and \t (0x09) because they
# are valid whitespace; everything else — including ESC (0x1B), \r,
# DEL (0x7F), and all C1 sequences (OSC 8/52, ANSI clear, etc.) — is
# stripped so it can never reach the terminal.
_UNSAFE_CONTROL = re.compile(
    r"["
    r"\x00-\x08"              # C0: NUL–BS
    r"\x0b-\x0d"               # 0x0B–0x0D: VT, FF, CR
    r"\x0e-\x1f"               # remaining C0  (ESC = 0x1B)
    r"\x7f"                    # DEL
    r"\x80-\x9f"               # C1 range
    r"]",
)


def sanitize(text: str) -> str:
    """Remove all control characters except ``\\n`` and ``\\t``.

    Strips C0 (including ESC ``\\x1b`` and ``\\r``), DEL ``\\x7f``,
    and the entire C1 block ``\\x80``–``\\x9f`` so they never reach
    the terminal — blocking ANSI/OSC injection via untrusted text.
    """
    return _UNSAFE_CONTROL.sub("", text)


def chapter_count(n: int) -> str:
    """Return ``"1 chapter"`` or ``"{n} chapters"``."""
    return f"{n} chapter" if n == 1 else f"{n} chapters"


def chapters_heading(chapters: list[ChapterSummary]) -> str:
    """Return ``"Sections (detected)"`` when all summaries were detected,
    otherwise ``"Chapters"`` (also for ``[]``)."""
    if chapters and all(c.source == "detected" for c in chapters):
        return "Sections (detected)"
    return "Chapters"


def section_header(title: str, width: int = 80) -> str:
    """``── Title ───…`` — the terminal section header, padded with box
    drawing dashes to *width* characters.

    The single source for terminal headers (Área 27, 2026-12-18): the
    live printer passes the terminal width, the file renderers the
    default 80 — so what scrolls by and what lands in ``-o`` files agree.
    A title longer than *width* is returned unpadded.
    """
    head = f"── {title} "
    if width <= len(head):
        return head
    return head + "─" * (width - len(head))


def metadata_line(content: Content) -> str:
    """The terminal header line: ``channel · Dur. · N chapters · date · URL``.

    Shared by ``layout()`` and the live printer so both render the same
    metadata (Área 27).  The thumbnail URL is dropped (terminal noise);
    the video URL appears only for sources with a video id.
    """
    parts = [sanitize(content.channel), format_duration(content.duration)]
    chapters = getattr(content, "chapters", None)
    if chapters:
        parts.append(chapter_count(len(chapters)))
    ud = getattr(content, "upload_date", None)
    if ud and len(ud) == 8 and ud.isdigit():
        parts.append(sanitize(format_upload_date(ud)))
    video_id = getattr(content, "video_id", "")
    if video_id:
        parts.append(f"youtube.com/watch?v={sanitize(video_id)}")
    return " · ".join(parts)


def format_length(seconds: float) -> str:
    """Format seconds as ``2m10`` (minutes + seconds, whole seconds).

    Minutes may pass 59 (e.g. ``74m10``).
    """
    m = int(seconds) // 60
    s = int(seconds) % 60
    return f"{m}m{s:02d}"


def format_duration(seconds: int) -> str:
    """Format seconds as ``Dur. 34m10`` (minutes + seconds)."""
    return f"Dur. {format_length(seconds)}"


def format_timestamp(seconds: float) -> str:
    """Format seconds as ``mm:ss`` or ``h:mm:ss`` from one hour."""
    total = int(seconds)
    m = total // 60
    s = total % 60
    if m >= 60:
        return f"{m // 60}:{m % 60:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_upload_date(value: str) -> str:
    """Convert ``YYYYMMDD`` to ``YYYY-MM-DD``; pass through anything else."""
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return value


@dataclass(frozen=True)
class Line:
    """One output line: optional style, the plain text, and an optional link."""

    style: str  # "", "bold" or "dim"
    text: str
    link: str | None = None


def analysis_lines(analysis: dict[str, object]) -> list[str]:
    """Build plain-text analysis lines from a parsed analysis dict.

    Called by the terminal, markdown, and print renderers.  Each line
    follows these rules:

    - ``Sentiment: <label> (<overall with 2 decimals>) — <notes>``
      (dash only when *notes* exists);
    - ``Tone: <formality>, <register> (<confidence with 2 decimals>) —
      <features separated by ", ">`` (dash only when *features* exists);
    - ``Pacing: <pacing>, <wpm> wpm — <rhetorical_devices separated
      by ", ">`` (dash only when *devices* exist);
    - a dimension that is ``None`` → ``<Name>: (not available)``;
    - a dimension with no valid fields is not shown (not requested).
    """
    lines: list[str] = []
    # Only show the dimensions that exist in the analysis dict (i.e. the
    # requested ones).  When --analyze sentiment is used, the analysis dict
    # only has 'sentiment', so tone and rhythm must NOT appear (even as
    # '(not available)').
    for dim_name in ("sentiment", "tone", "rhythm"):
        if dim_name not in analysis:
            continue  # not requested → do not show
        val = analysis[dim_name]
        if val is None:
            # 2026-12-11: the rhythm dimension displays as "Pacing" (the
            # English word for the speech pace); the others match their key.
            label = {"sentiment": "Sentiment", "tone": "Tone",
                     "rhythm": "Pacing"}[dim_name]
            lines.append(f"{label}: (not available)")
            continue
        d = val
        if dim_name == "sentiment":
            label = d.get("label", "")
            overall = d.get("overall")
            notes = d.get("notes", "")
            sentiment_label = ""
            if label:
                sentiment_label = str(label)
            confidence_str = ""
            if overall is not None and isinstance(overall, (int, float)):
                confidence_str = f" ({overall:.2f})"
            line = f"Sentiment: {sentiment_label}{confidence_str}"
            tail_parts: list[str] = []
            if notes and isinstance(notes, str):
                tail_parts.append(str(notes))
            if tail_parts:
                line += f" — {tail_parts[0]}"
            lines.append(line)
        elif dim_name == "tone":
            formality = d.get("formality", "")
            register = d.get("register", "")
            confidence = d.get("confidence")
            features = d.get("features", [])
            # Build prefix: formality, register (confidence)
            prefix_parts: list[str] = []
            if formality:
                prefix_parts.append(str(formality))
            if register:
                prefix_parts.append(str(register))
            confidence_str = ""
            if confidence is not None and isinstance(confidence, (int, float)):
                confidence_str = f" ({confidence:.2f})"
            line = f"Tone: {', '.join(prefix_parts)}{confidence_str}"
            feat_parts: list[str] = [
                str(f) for f in features if f
            ]
            if feat_parts:
                line += f" — {', '.join(feat_parts)}"
            lines.append(line)
        elif dim_name == "rhythm":
            pacing = d.get("pacing", "")
            devices = d.get("rhetorical_devices", [])
            wpm = d.get("words_per_minute")
            pp: list[str] = []
            if pacing:
                pp.append(str(pacing))
            if wpm is not None:
                pp.append(f"{wpm} wpm")
            dev_parts: list[str] = [
                str(d) for d in devices if d
            ]
            tail_parts: list[str] = []
            if dev_parts:
                tail_parts.append(", ".join(dev_parts))
            line = f"Pacing: {', '.join(pp)}"
            if tail_parts:
                line += f" — {tail_parts[0]}"
            lines.append(line)
    return lines
