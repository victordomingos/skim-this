"""T-shirt-size mappings for summaries and key-points."""

from __future__ import annotations

# Sentence-range for SUMMARY (shorter = more sentences, longer = fewer).
SENTENCES: dict[str, str] = {
    "xs": "1",
    "s": "2",
    "m": "2-3",
    "l": "3",
    "xl": "3-5",
}

# Key-point count for KEYPOINTS.
POINTS: dict[str, str] = {
    "xs": "2",
    "s": "3",
    "m": "4-5",
    "l": "5-6",
    "xl": "6-8",
}

SIZES: tuple[str, str, str, str, str] = ("xs", "s", "m", "l", "xl")
DEFAULT_SIZE: str = "l"
