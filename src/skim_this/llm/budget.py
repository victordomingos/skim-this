"""Transcript budget and truncation.

Estimates characters (not a tokenizer) that fit the model's context,
using the public constants ``MIN_BUDGET_CHARS``, ``RESERVED_TOKENS``,
and ``CHARS_PER_TOKEN``.
"""

from __future__ import annotations

# Characters per token (conservative estimate).
CHARS_PER_TOKEN = 3
# Tokens reserved for system prompt, response format, etc.
RESERVED_TOKENS = 3000
# Minimum budget (avoid truncating very short transcripts).
MIN_BUDGET_CHARS = 4000

# Marker used when a long transcript is split.
CUT_MARKER = " ... [mid-transcript omitted] ... "


def transcript_budget(
    llm: object | None,
    max_chars: int | None,
) -> int | None:
    """Decide the transcript character budget.

    Priority:
    1. ``max_chars == 0`` → ``None`` (no limit).
    2. ``max_chars > 0`` → ``max_chars``.
    3. ``llm.context_length()`` returns an int →
       ``max(MIN_BUDGET_CHARS, (context - RESERVED_TOKENS) * CHARS_PER_TOKEN)``.
    4. Otherwise → ``None`` (no limit).
    """
    if max_chars == 0:
        return None
    if max_chars is not None:
        return max_chars

    cl = getattr(llm, "context_length", None)
    if callable(cl):
        ctx = cl()
        if isinstance(ctx, int) and ctx > 0:
            return max(
                MIN_BUDGET_CHARS, (ctx - RESERVED_TOKENS) * CHARS_PER_TOKEN
            )

    return None


def fit_transcript(text: str, budget: int | None) -> str:
    """Fit *text* within *budget* characters.

    When ``budget`` is ``None`` or the text fits, returns it unchanged.
    Otherwise truncates: first ``2/3`` of the budget, then the marker,
    then the remainder so the full text is preserved.  The result has
    at most ``budget`` characters.
    """
    if budget is None or len(text) <= budget:
        return text

    # Reserve space for the marker.
    available = budget - len(CUT_MARKER)
    head = int(available * 2 / 3)  # first 2/3
    tail = available - head        # last 1/3
    return text[:head] + CUT_MARKER + text[-tail:]


def cut_notice(budget: int, total: int) -> str:
    """Return the cut-to-budget notice message."""
    return (
        f"Transcript cut to {budget} of {total} characters "
        "to fit the model context "
        "(--max-chars to change)."
    )


def split_notice(parts: int, total: int, budget: int) -> str:
    """Return the split-into-parts notice message."""
    return (
        f"Transcript of {total} characters split into {parts} parts "
        f"of up to {budget} characters "
        "to fit the model context (--max-chars to change)."
    )


def fit_conversation(
    context_chars: int,
    pairs: list[tuple[str, str]],
    context_length: int,
    reserve_answer: int,
) -> tuple[list[tuple[str, str]], str | None]:
    """Fit conversation pairs within the context budget.

    Returns ``(pairs_to_send, notice | None)`` where *notice* is a
    user-visible warning when pairs were truncated or dropped.

    Heuristic: tokens ≈ chars/4 (documented; a real tokenizer is out
    of scope — recommended OK for v1).  Strategy:

    1. **Drop pairs from the front** (oldest first) until it fits;
    2. If even one pair alone doesn't fit at the front, truncate its
       answer with :const:`CUT_MARKER` and set the notice.

    Dropping from the front is deliberate: cache breaks once in that
    turn; subsequent turns hit the new prefix again.

    *context_chars* is the available character budget (total context
    length minus reserved tokens).  *context_length* is the model's
    max context (used to compute the budget).  *reserve_answer* is
    the response limit (:attr:`LlmConfig.max_tokens`).
    """
    CHAR_TO_TOKEN = 4  # conservative heuristic
    reserved_tokens_for_prefix = 3000  # system + base context

    # Compute the budget: context_length - reserved - reserve_answer
    budget = context_length - reserved_tokens_for_prefix - reserve_answer if context_length else None
    if budget is None:
        # No limit: send all pairs.
        return pairs, None

    # Estimate char budget from token budget.
    char_budget = budget * CHAR_TO_TOKEN

    # Calculate total chars for all pairs (question + answer).
    total_chars = 0
    for q, a in pairs:
        total_chars += len(q) + len(a)

    if total_chars <= char_budget:
        return pairs, None

    # Need to drop or truncate.
    # Strategy 1: Drop oldest pairs from the front until it fits.
    accumulated = 0
    for i, (q, a) in enumerate(pairs):
        accumulated += len(q) + len(a)
        remaining = total_chars - accumulated
        if remaining <= char_budget:
            return pairs[i:], None

    # Even one pair doesn't fit: truncate the first pair's answer.
    notice = (
        f"Earlier conversation was truncated to fit the model context "
        f"(context length {context_length})."
    )
    # Keep just the first pair but truncate its answer.
    if pairs:
        q0, a0 = pairs[0]
        cut_a = a0[:char_budget - len(q0) - len(CUT_MARKER)] if char_budget > len(q0) else ""
        return [(q0, cut_a)], notice
    return [], notice


# Chat history budget (2026-12-12): when the model does not report its
# context length, keep this many of the most recent (question, answer)
# pairs (free-form chat: this many messages) — a bounded, predictable
# request instead of an unbounded one.
CHAT_HISTORY_FALLBACK_PAIRS = 6
CHAT_FALLBACK_MESSAGES = 12


def chat_context_chars(
    llm: object,
    reserve_answer: int,
    context_override: int | None = None,
) -> int | None:
    """Character budget for one chat turn (transcript + history + prompt).

    ``(context_length - RESERVED_TOKENS - reserve_answer)`` tokens,
    converted with :data:`CHARS_PER_TOKEN`; ``reserve_answer`` is the
    response limit (``LlmConfig.max_tokens``), so the answer always has
    room.  The context length comes from *context_override* when given
    (``LLM_CONTEXT_TOKENS`` — the operator's hint for servers that do
    not report one), else ``llm.context_length()``.  Returns ``None``
    when neither yields a positive int (callers then use the fallback
    pair/message counts).  Floored at :data:`MIN_BUDGET_CHARS`, like
    :func:`transcript_budget`.
    """
    ctx: object = context_override
    if not (isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0):
        cl = getattr(llm, "context_length", None)
        ctx = cl() if callable(cl) else None
    if not (isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0):
        return None
    return max(MIN_BUDGET_CHARS, (ctx - RESERVED_TOKENS - reserve_answer) * CHARS_PER_TOKEN)


def fit_chat_history(
    context_chars: int | None,
    transcript_chars: int,
    pairs: list[tuple[str, str]],
    reserve_chars: int = 0,
) -> tuple[list[tuple[str, str]], str | None]:
    """Keep the most recent (question, answer) pairs that fit the chat budget.

    *context_chars* is the whole turn's character budget
    (:func:`chat_context_chars`); the transcript keeps its share first —
    it is the report chat's core context — and history fills what is
    left, **oldest pairs dropped first**.  *reserve_chars* (Área 33,
    Fase D) reserves space for the rolling digest of the dropped
    interval.  ``None`` (unknown context) keeps the last
    :data:`CHAT_HISTORY_FALLBACK_PAIRS` pairs, no notice.  When not even
    the most recent pair fits, its answer is truncated with
    :data:`CUT_MARKER`.  Returns ``(pairs_to_send, notice | None)``; the
    notice is user-visible when pairs were dropped or truncated.
    """
    if not pairs:
        return [], None
    if context_chars is None:
        return pairs[-CHAT_HISTORY_FALLBACK_PAIRS:], None
    remaining = context_chars - transcript_chars - reserve_chars
    if remaining <= len(CUT_MARKER):
        return [], ("Earlier conversation was dropped to fit the model context.")
    total = sum(len(q) + len(a) for q, a in pairs)
    if total <= remaining:
        return pairs, None
    start = 0
    accumulated = total
    while start < len(pairs) - 1 and accumulated > remaining:
        accumulated -= len(pairs[start][0]) + len(pairs[start][1])
        start += 1
    if accumulated > remaining:
        # The most recent pair alone does not fit: truncate its answer.
        q, a = pairs[-1]
        room = remaining - len(q) - len(CUT_MARKER)
        if room <= 0:
            return [], ("Earlier conversation was dropped to fit the model context.")
        return ([(q, a[:room] + CUT_MARKER)],
                ("The conversation was truncated to fit the model context."))
    notice = "Earlier conversation was dropped to fit the model context." if start else None
    return pairs[start:], notice


def fit_chat_messages(
    context_chars: int | None,
    messages: list[tuple[str, str]],
    reserve_chars: int = 0,
) -> tuple[list[tuple[str, str]], str | None]:
    """Keep the most recent free-form messages that fit the chat budget.

    Same policy as :func:`fit_chat_history` for a message list (no
    transcript, so history gets the whole budget): ``None`` keeps the
    last :data:`CHAT_FALLBACK_MESSAGES` messages; otherwise the oldest
    messages are dropped first, and the most recent message is truncated
    when it alone does not fit.  *reserve_chars* (Área 33, Fase D)
    reserves space for the rolling digest of the dropped interval.
    Returns ``(messages_to_send, notice | None)``.
    """
    if not messages:
        return [], None
    if context_chars is None:
        return messages[-CHAT_FALLBACK_MESSAGES:], None
    budget = context_chars - reserve_chars
    total = sum(len(text) for _, text in messages)
    if total <= budget:
        return messages, None
    start = 0
    accumulated = total
    while start < len(messages) - 1 and accumulated > budget:
        accumulated -= len(messages[start][1])
        start += 1
    if accumulated > budget:
        role, text = messages[-1]
        room = budget - len(CUT_MARKER)
        if room <= 0:
            return [], ("Earlier messages were dropped to fit the model context.")
        return ([(role, text[:room] + CUT_MARKER)],
                ("The conversation was truncated to fit the model context."))
    notice = "Earlier messages were dropped to fit the model context." if start else None
    return messages[start:], notice
