"""Transcript translation (Área 29).

The model translates the transcript **in numbered lines** — the same count
and order — so the timestamps survive the round trip.  The job chunks the
lines (a long transcript is many calls), translates each chunk and stitches
the results back onto the original line starts.

``parse`` is strict: the numbered reply must carry every expected number.
A misaligned reply returns ``None`` (the job retries once, then fails — a
half-aligned translation would put the wrong text at the wrong timestamps).
"""

from __future__ import annotations

import re

__all__ = ("build_prompt", "parse", "chunk_lines", "build_description_prompt",
           "CHUNK_MAX_CHARS", "CHUNK_MAX_LINES")

# One chunk per LLM call: bounded by characters (the budget machinery's
# neighbourhood) and by line count (the numbered reply stays manageable).
CHUNK_MAX_CHARS = 6000
CHUNK_MAX_LINES = 60


def build_prompt(language: str, lines: list[str]) -> str:
    """The numbered translation request for one chunk.

    *lines* are the chunk's texts, in order; the model must answer with
    the same numbering, one translated line per input line.
    """
    numbered = "\n".join(f"{i}. {text}" for i, text in enumerate(lines, start=1))
    return (
        f"Translate each numbered line into {language}. Keep the numbering, "
        "the count and the order — one translated line per input line. "
        "Keep names and terms that are usually left untranslated. No "
        "meta-commentary, no explanations.\n\n"
        f"{numbered}"
    )


def build_description_prompt(language: str, description: str) -> str:
    """The description translation request (Área 29): one call — a description
    is free text, not lines.  URLs and timestamps must survive (the popup
    turns them into links); only the words change."""
    return (
        f"Translate this video description into {language}. Keep URLs, "
        "timestamps and line breaks exactly as they are — only the words "
        "change. No meta-commentary, no explanations.\n\n"
        f"{description}"
    )


def parse(reply: str, count: int) -> list[str] | None:
    """The translated lines from a numbered reply; ``None`` when misaligned.

    Two passes: the numbered lines (``N. text`` / ``N) text``), then — when
    the numbering is broken — the plain non-empty lines.  Both must yield
    exactly *count* lines, in order.
    """
    found: dict[int, str] = {}
    for m in re.finditer(r"^\s*(\d+)[.)]\s*(.+?)\s*$", reply, re.MULTILINE):
        n = int(m.group(1))
        if 1 <= n <= count and n not in found:
            found[n] = m.group(2)
    if len(found) == count:
        return [found[i] for i in range(1, count + 1)]
    plain = [ln.strip() for ln in reply.splitlines() if ln.strip()]
    if len(plain) == count:
        return plain
    return None


def chunk_lines(
    lines: list[tuple[float, str]],
    max_chars: int = CHUNK_MAX_CHARS,
    max_lines: int = CHUNK_MAX_LINES,
) -> list[list[tuple[float, str]]]:
    """Group consecutive ``(start, text)`` lines into chunks.

    A chunk ends when either bound is reached (a single line over the
    character bound stays alone in its own chunk — the timestamps must not
    be dropped).
    """
    chunks: list[list[tuple[float, str]]] = []
    current: list[tuple[float, str]] = []
    current_chars = 0
    for line in lines:
        size = len(line[1])
        if current and (current_chars + size > max_chars or len(current) >= max_lines):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(line)
        current_chars += size
    if current:
        chunks.append(current)
    return chunks