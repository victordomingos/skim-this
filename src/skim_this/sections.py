"""skim_this.sections — validate and expand ``-s`` section strings.

Section names: ``summary``, ``keypoints``, ``chapters``, ``questions``,
``analysis``.

Letters (one per section, in order): ``s``, ``k``, ``c``, ``q``, ``a``.

``parse_sections("sc")`` → ``("summary", "chapters")``.
``parse_sections("summary,s")`` → ``("summary",)``  (duplicates dropped).
"""

from __future__ import annotations

# Ordered: the canonical section names.
SECTIONS: tuple[str, ...] = (
    "summary",
    "keypoints",
    "chapters",
    "questions",
    "analysis",
)

# One letter per section, in the same order.
LETTERS: tuple[str, ...] = ("s", "k", "c", "q", "a")

#: A mapping from single letter (lowered) to its section name.
_LETTER_TO_SECTION: dict[str, str] = dict(zip(LETTERS, SECTIONS))

#: A human-readable list of sections with their letters, for error messages.
CHOICES: str = "s summary, k keypoints, c chapters, q questions, a analysis"


def explain(item: str) -> str:
    """Return a reason why a run of letters is invalid, or ``""``.

    *item* must look like a run of letters (2+ characters, all letters,
    at least half of them are section letters).  The first repeated
    section letter wins over the first character that is not a section
    letter.

    Examples::

        >>> explain("sksaq")
        'the letter "s" is repeated'
        >>> explain("sx")
        '"x" is not a section letter'
        >>> explain("summery")
        ''
    """
    # Must look like a run of letters: 2+ chars, all alpha, at least
    # half are known section letters.
    if len(item) < 2:
        return ""
    if not item.isalpha():
        return ""
    section_hits = sum(1 for c in item.lower() if c in _LETTER_TO_SECTION)
    if section_hits < len(item) / 2:
        return ""

    # Check for first repeated section letter.
    seen: set[str] = set()
    for c in item.lower():
        if c in _LETTER_TO_SECTION:
            sec = _LETTER_TO_SECTION[c]
            if sec in seen:
                return f'the letter "{c}" is repeated'
            seen.add(sec)
        else:
            # Not a section letter — only report if we haven't
            # already found a repeat.
            pass

    # Check for first non-section letter (only if no repeat found).
    if not seen:
        return ""
    for c in item.lower():
        if c not in _LETTER_TO_SECTION:
            return f'"{c}" is not a section letter'

    return ""


class SectionsError(ValueError):
    """Raised when ``parse_sections`` finds invalid input.

    Attributes:
        unknown: Items that could not be parsed, as written and in order.
            Empty tuple when there were no items at all.
        reasons: One reason per item from ``unknown`` (``""`` when the
            item does not look like a run of letters).
    """

    def __init__(self, unknown: tuple[str, ...]) -> None:
        self.unknown: tuple[str, ...] = unknown
        self.reasons: tuple[str, ...] = tuple(explain(item) for item in unknown)

        if not unknown:
            msg = "no sections specified"
        else:
            parts: list[str] = []
            for item, reason in zip(unknown, self.reasons):
                part = f"{item}"
                if reason:
                    part += f" ({reason})"
                parts.append(part)
            msg = f"unknown section(s): {', '.join(parts)}"
        super().__init__(msg)


def parse_sections(text: str) -> tuple[str, ...]:
    """Parse a ``-s`` value into an ordered, deduplicated section tuple.

    Items are separated by commas, each is stripped, and empty items are
    skipped.  Case is ignored for matching.

    An item is either a full section name, or a run of **distinct**
    known one-letter abbreviations, expanded in the order written.

    Returns:
        An ordered tuple of section names with duplicates dropped.

    Raises:
        SectionsError: When there are no valid items, or unknown items
        are found.

    Example::

        >>> parse_sections("sc")
        ('summary', 'chapters')
        >>> parse_sections("summary,s")
        ('summary',)
    """
    raw_parts = text.split(",")

    # Expand every part, collecting known names and collecting unknowns.
    result_order: list[str] = []
    unknown_list: list[str] = []
    seen: set[str] = set()

    for raw in raw_parts:
        part = raw.strip()
        if not part:
            continue

        # Try to expand as letters (case-insensitive).
        lower = part.lower()
        if all(letter in _LETTER_TO_SECTION for letter in lower) \
                and len(set(lower)) == len(lower):
            # All characters are valid, distinct letters.
            for ch in lower:
                sec = _LETTER_TO_SECTION[ch]
                if sec not in seen:
                    result_order.append(sec)
                    seen.add(sec)
        elif lower in _LETTER_TO_SECTION:
            # A single known letter.
            sec = _LETTER_TO_SECTION[lower]
            if sec not in seen:
                result_order.append(sec)
                seen.add(sec)
        elif lower in SECTIONS:
            # A full section name.
            if lower not in seen:
                result_order.append(lower)
                seen.add(lower)
        else:
            unknown_list.append(part)

    if unknown_list:
        raise SectionsError(tuple(unknown_list))

    if not result_order:
        raise SectionsError(())

    return tuple(result_order)
