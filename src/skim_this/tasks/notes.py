"""Notes for one part of a long transcript: prompt and joining helpers."""

from __future__ import annotations


MAX_NOTES = 12
DESCRIPTION_CHARS = 300


def build_prompt(*, title: str, description: str, part: str, index: int, total: int) -> str:
    """Build the notes prompt for one part of a long transcript.

    The title, description and part text are inserted verbatim (f-strings only,
    never ``str.format``), so braces in user text survive untouched.  An empty
    description removes its header line entirely; the prompt always ends with
    the part's own text.
    """
    label = f"Part {index} of {total}"
    header: list[str] = [f"You are given {label} of a video transcript."]
    header.append(
        f"Write at most {MAX_NOTES} short notes about this part, covering the "
        "facts, numbers, names and conclusions it states."
    )
    header.append('Write one note per line, each starting with "• ".')
    header.append("Write your notes in the same language as the transcript; they will be translated later.")
    header.append("Do not write an introduction, do not summarize the whole video and add no commentary of your own.")
    header.append(f"Video title: {title}")
    desc = description.strip()[:DESCRIPTION_CHARS]
    if desc:
        header.append(f"Description: {desc}")
    return "\n".join(header) + f"\n\n{label}:\n{part}"


def join_notes(notes: list[str]) -> str:
    """Join the notes of all parts into the block for the final request.

    Each part becomes ``Part i of n:`` followed by its stripped notes, or
    ``(no notes)`` when it has none; blocks are separated by a blank line and
    an empty list gives the empty string.
    """
    if not notes:
        return ""
    total = len(notes)
    blocks = [_make_block(n, i, total) for i, n in enumerate(notes, start=1)]
    return "\n\n".join(blocks)


def _make_block(text: str, number: int, total: int) -> str:
    """Return a ``Part i of n:`` block for a single note entry."""
    content = text.strip() or "(no notes)"
    return f"Part {number} of {total}:\n{content}"


def group_notes(notes: list[str], budget: int) -> list[str]:
    """Group joined notes into blocks of at most *budget* characters.

    Builds the same ``Part i of n:`` blocks that ``join_notes`` builds,
    then packs consecutive blocks greedily into groups: a block joins the
    current group (separated by a blank line) while the group stays within
    *budget* characters; otherwise it starts a new group.  A block longer
    than the budget is a group on its own and is never cut.

    An empty list gives ``[]``.  A budget of 0 or less raises ``ValueError``.

    Joining the returned groups with a blank line gives exactly
    ``join_notes(notes)``.
    """
    if budget <= 0:
        raise ValueError("budget must be a positive integer")
    if not notes:
        return []
    total = len(notes)
    blocks = [_make_block(n, i, total) for i, n in enumerate(notes, start=1)]

    groups: list[str] = []
    current_parts: list[str] = []

    for block in blocks:
        candidate = "\n\n".join(current_parts + [block]) if current_parts else block
        if len(candidate) <= budget:
            current_parts.append(block)
        else:
            # Start a new group with this block
            if current_parts:
                groups.append("\n\n".join(current_parts))
            # The block alone (a block longer than budget is its own group)
            if len(block) <= budget:
                current_parts = [block]
            else:
                # Block longer than budget → group on its own, never cut
                groups.append(block)
                current_parts = []

    if current_parts:
        groups.append("\n\n".join(current_parts))
    return groups


def build_condense_prompt(*, title: str, notes: str, index: int, total: int) -> str:
    """Build the condense prompt for one group of joined notes.

    The title and notes text are inserted verbatim (f-strings only,
    never ``str.format``), so braces in user text survive untouched.

    The prompt asks the LLM to merge the notes of consecutive transcript
    parts into at most ``MAX_NOTES`` short notes, in the same language
    as the notes, with no introduction or commentary.

    Returns a prompt that ends with ``Group {index} of {total}:`` on its
    own line, followed by the notes text.
    """
    header: list[str] = [f"You are given Group {index} of {total} of notes on consecutive parts of a video transcript."]
    header.append(
        f"Merge these notes into at most {MAX_NOTES} short notes, keeping the facts, numbers, names and conclusions."
    )
    header.append('Write one note per line, each starting with "• ".')
    header.append("Write your notes in the same language as the notes; do not translate them.")
    header.append("Do not write an introduction, do not summarize the whole video and add no commentary of your own.")
    header.append(f"Video title: {title}")
    return f"\n".join(header) + f"\n\nGroup {index} of {total}:\n{notes}"
