"""Detect a reply that loops: the same block of text, over and over.

Pure logic, no I/O.  The LLM clients feed the reply into a
``RepetitionGuard`` (streaming: each piece; otherwise: the whole reply)
and, once it fires, trim the loop with ``trim_repetition``.

A loop is a block of ``MIN_BLOCK``..``MAX_BLOCK`` characters that ends
the reply ``TIMES`` times in a row (exact characters).  Shorter blocks
are normal prose (lists, formatting); longer blocks are unlikely to
repeat in full.
"""

from __future__ import annotations

MIN_BLOCK = 20
MAX_BLOCK = 400
TIMES = 4


def repeated_block(text: str) -> int | None:
    """Length of the shortest looping block at the end of *text*.

    A block of length ``L`` "ends the text" when the last ``TIMES * L``
    characters are exactly ``TIMES`` copies of the last ``L``.  Returns
    the shortest such ``L`` in ``MIN_BLOCK``..``MAX_BLOCK`` (the real
    period of a longer phrase), or ``None``.
    """
    n = len(text)
    if n < MIN_BLOCK * TIMES:
        return None
    for block in range(MIN_BLOCK, MAX_BLOCK + 1):
        # Necessary condition, checked in place (one small slice): the
        # last two copies must be equal.  Fails on the first mismatched
        # character for ordinary text, so the full check below almost
        # never runs.
        if not text.startswith(text[-block:], n - 2 * block):
            continue
        if text[-TIMES * block:] == text[-block:] * TIMES:
            return block
    return None


def trim_repetition(text: str) -> tuple[str, bool]:
    """Trim a trailing loop, keeping only the first copy of the block.

    Returns ``(text, False)`` unchanged when the text does not end in a
    loop.  When it does, the whole run of copies at the end (a reply
    may hold more than ``TIMES`` of them) is kept down to its first
    copy, and ``True``.
    """
    block = repeated_block(text)
    if block is None:
        return text, False
    unit = text[-block:]
    # Count the whole run of copies at the end (≥ TIMES of them).
    copies = TIMES
    while text[-(copies + 1) * block:] == unit * (copies + 1):
        copies += 1
    keep = (copies - 1) * block
    return text[: len(text) - keep], True


class RepetitionGuard:
    """Incremental ``repeated_block`` for replies that arrive in pieces.

    ``feed(piece)`` appends *piece* to the reply so far and says whether
    it now ends in a loop.  Once it has said ``True`` it keeps saying it
    (the loop is established — stop reading).
    """

    def __init__(self) -> None:
        self._text = ""
        self._fired = False

    def feed(self, piece: str) -> bool:
        if self._fired:
            return True
        if piece:
            self._text += piece
        self._fired = repeated_block(self._text) is not None
        return self._fired
