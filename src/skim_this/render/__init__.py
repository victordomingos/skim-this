"""Public API for the rendering library.

All rendering logic moved from ``skim_this.cli`` into this package.
GUI back-ends can import these functions without loading Rich or Typer.
"""

from __future__ import annotations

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
from .json_format import to_json
from .markdown import to_markdown
from .pace import PaceWindow, average_pace, speaking_pace
from .text import chapter_section, layout, to_text

__all__: tuple[str, ...] = (
    "Line",
    "PaceWindow",
    "analysis_lines",
    "average_pace",
    "chapter_count",
    "chapters_heading",
    "chapter_section",
    "format_duration",
    "format_length",
    "format_timestamp",
    "format_upload_date",
    "layout",
    "sanitize",
    "speaking_pace",
    "to_json",
    "to_markdown",
    "to_text",
)
