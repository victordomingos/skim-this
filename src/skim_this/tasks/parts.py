"""Split transcript lines into parts that fit a character budget."""

from __future__ import annotations

from collections.abc import Sequence

# Above this many parts, cut instead of splitting: a tiny budget would
# otherwise mean hundreds of requests (one notes request per part).
MAX_PARTS = 50

# With a budget under this, cut instead of splitting: a part of a few hundred
# characters is not worth a whole LLM request.
MIN_PART_CHARS = 1000


def split_lines(lines: Sequence[str], budget: int) -> list[str]:
    """Group caption lines into parts of at most *budget* characters.

    Lines are stripped, inner whitespace runs become single spaces and empty
    lines are skipped.  A line that fits in the budget is one unit, so the
    cuts fall at the pauses between lines; a line longer than the budget is
    first cut at spaces into pieces of at most *budget* characters (a word
    longer than the budget is still cut into chunks of exactly *budget*
    characters), each piece becoming a unit.  Units are then greedily packed,
    separated by single spaces like ``Transcript.text``, so no text is lost:
    joining the parts reproduces the normalized lines.
    """

    def pack(words: Sequence[str]) -> list[str]:
        # Greedy packing: *words* (each at most *budget* characters long) join
        # the current string whenever it still fits, with one space between.
        packed: list[str] = []
        current: list[str] = []
        length = 0
        for word in words:
            if current and length + 1 + len(word) > budget:
                packed.append(" ".join(current))
                current, length = [], 0
            length = len(word) if not current else length + 1 + len(word)
            current.append(word)
        if current:
            packed.append(" ".join(current))
        return packed

    if budget <= 0:
        raise ValueError(f"budget must be positive, got {budget}")

    # One unit per line; an over-long line is cut at spaces into pieces of at
    # most *budget* characters (over-long words hard-cut first).
    units: list[str] = []
    for raw in lines:
        line = " ".join(raw.split())
        if not line:
            continue
        if len(line) <= budget:
            units.append(line)
            continue
        words: list[str] = []
        for word in line.split():
            if len(word) > budget:
                words.extend(word[i : i + budget] for i in range(0, len(word), budget))
            else:
                words.append(word)
        units.extend(pack(words))

    # Greedy over the units: a unit joins the current part whenever it still
    # fits; otherwise the part is closed and the unit starts a new one.
    return pack(units)


def lines_by_chapter(
    lines: Sequence[object],
    chapters: Sequence[object],
) -> list[list[str]]:
    """Assign each line to a chapter and return their caption texts.

    *lines* are transcript line objects with ``.start`` and ``.text``;
    *chapters* are objects with a ``.start`` attribute.  One list of texts
    is returned per chapter, in chapter order (sorted by start time,
    whatever the input order).

    The same rule as :func:`split_chapters`: a line goes to the last
    chapter (by start) that begins at or before that line; lines before
    the first chapter go to the first chapter.  A chapter with no lines
    gets an empty list.  No chapters gives ``[]``.
    """
    sorted_chapters = sorted(chapters, key=lambda c: c.start)
    if not sorted_chapters:
        return []
    chapter_lines: list[list[str]] = [[] for _ in sorted_chapters]
    for line in lines:
        line_start = line.start
        # Last chapter that starts at or before the line; a line before
        # the first chapter goes to the first chapter.
        assigned = 0  # default: first chapter
        for c_idx, ch in enumerate(sorted_chapters):
            if ch.start <= line_start:
                assigned = c_idx
            else:
                break
        chapter_lines[assigned].append(line.text)
    return chapter_lines


def split_chapters(
    lines: Sequence[object],
    chapters: Sequence[object],
    budget: int,
) -> list[str]:
    """Split transcript lines at chapter boundaries, then pack greedily.

    *lines* are transcript line objects with ``.start`` and ``.text``.
    *chapters* are objects with a ``.start`` attribute.

    Each line is assigned to the last chapter (by start) that begins at or
    before that line (:func:`lines_by_chapter`); lines before the first
    chapter go to the first chapter.  Each chapter's assigned lines are
    split with :func:`split_lines`, and
    the resulting pieces are greedily packed (a piece joins the current part,
    separated by one space, while it fits the budget; otherwise a new part
    starts).

    Returns:
        - With no chapters, or one chapter, the result is exactly
          ``split_lines([line.text for line in lines], budget)``.
        - Small chapters in a row share one part.
        - A cut falls at a chapter boundary unless a chapter is longer
          than the budget.
        - Joining the parts with one space gives the normalized text.
        - A budget of 0 or less raises ``ValueError``.
    """
    if budget <= 0:
        raise ValueError(f"budget must be positive, got {budget}")

    # Sort chapters by start time (order in input doesn't matter)
    sorted_chapters = sorted(chapters, key=lambda c: c.start)

    # If no chapters: just do split_lines on all line texts
    if not sorted_chapters:
        return split_lines([line.text for line in lines], budget)

    # Assign each line to the last chapter that starts at or before it
    # (lines before the first chapter go to the first chapter).
    chapter_lines = lines_by_chapter(lines, sorted_chapters)

    # Split each chapter's lines; collect non-empty results
    pieces: list[list[str]] = []
    for ch_lines in chapter_lines:
        if not ch_lines:
            pieces.append([])
        else:
            result = split_lines(ch_lines, budget)
            pieces.append(result)

    # Greedily pack: join pieces from each chapter, then pack across all
    result: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current_parts, current_len
        if current_parts:
            result.append(" ".join(current_parts))
            current_parts, current_len = [], 0

    for chapter_pieces in pieces:
        for piece in chapter_pieces:
            if current_parts and current_len + 1 + len(piece) > budget:
                flush()
            current_len = len(piece) if not current_parts else current_len + 1 + len(piece)
            current_parts.append(piece)

    flush()
    return result
