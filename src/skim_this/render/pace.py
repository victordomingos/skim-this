"""Speaking pace: words per minute over a video, from transcript lines.

No model or API calls.  Used by the web UI to draw the pace chart alongside
the analysis section.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor


@dataclass(frozen=True)
class PaceWindow:
    """One slice of the video with its word count and pace."""

    start: float
    end: float
    words: int
    wpm: int


def speaking_pace(lines: list, duration: float | None) -> list[PaceWindow]:
    """Return 30-second windows of speaking pace across the video.

    *lines* are objects with ``start`` (seconds) and ``text`` (str).
    *duration* is the video length in seconds (None when unknown).

    Returns an empty list when there are no lines to chart, or when the
    computed span is <= 0.
    """
    if not lines:
        return []

    # Compute the span: duration when > 0, else the last line's start
    if duration and duration > 0:
        span = duration
    else:
        span = max(line.start for line in lines)

    if span <= 0:
        return []

    # Number of windows: 30-s each, capped at 40
    n = min(40, ceil(span / 30))
    window_length = span / n

    windows: list[PaceWindow] = []
    for i in range(n):
        w_start = i * window_length
        w_end = (i + 1) * window_length

        # Count words for lines whose start falls in this window
        words = 0
        for line in lines:
            ls = line.start
            # before 0 → first window; at/after span → last window
            if ls < 0:
                idx = 0
            elif ls >= span:
                idx = n - 1
            else:
                idx = floor(ls / window_length)
            if idx == i:
                words += len(line.text.split())

        wpm = round(words * 60 / window_length)
        windows.append(PaceWindow(
            start=round(w_start, 10),
            end=round(w_end, 10) if i < n - 1 else span,
            words=words,
            wpm=wpm,
        ))

    return windows


def average_pace(lines: list, duration: float | None) -> int | None:
    """Return the overall words-per-minute, or None when there's nothing to chart."""
    windows = speaking_pace(lines, duration)
    if not windows:
        return None
    total_words = sum(w.words for w in windows)
    span = windows[-1].end
    return round(total_words * 60 / span)
