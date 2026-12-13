"""``skim_this.digest``: the rolling summary of the conversation the chat drops.

Área 33, Fase D (2026-12-12): when a conversation outgrows the model
context, the oldest turns used to be dropped with a visible notice.
Instead, the dropped interval is summarised into an **internal digest**
(never shown to the user) that travels with the request as "earlier
conversation":

- **incremental** — only the interval newly dropped since the last
  digest is summarised, folded into the previous text (one short
  summary, not a chain of summaries);
- **cached per session** — the digest lives on the stored row (the
  chat session row for free-form chat, the report's data JSON for a
  report chat); a new session starts clean;
- **fault-tolerant** — a failing summary never breaks the chat: the
  caller falls back to the plain drop + notice.

The digest is a hint, not a record: :data:`DIGEST_MAX_CHARS` caps it,
and the caller reserves its length out of the context budget before
fitting the recent turns.
"""

from __future__ import annotations

__all__ = ("DIGEST_MAX_CHARS", "DIGEST_SYSTEM", "valid_digest",
           "digest_prompt", "summarize", "rolling_digest")

# The digest stays a hint (~400 tokens): a cap, not a target.
DIGEST_MAX_CHARS = 1600

DIGEST_SYSTEM = (
    "You compress conversation history into short summaries. "
    "Output only the summary text — no preamble, no quotes."
)


def valid_digest(value: object) -> dict | None:
    """Validate a stored digest: ``{"text": <non-empty str>, "covered": <int ≥ 0>}``.

    ``covered`` counts the leading conversation items the text summarises.
    Anything else is ``None`` (a corrupt row must not break the chat).
    """
    if not isinstance(value, dict):
        return None
    text = value.get("text")
    covered = value.get("covered")
    if not isinstance(text, str) or not text.strip():
        return None
    if not isinstance(covered, int) or isinstance(covered, bool) or covered < 0:
        return None
    return {"text": text, "covered": covered}


def digest_prompt(language: str, existing: str | None, items: list[str]) -> str:
    """The summary request: fold *items* (and *existing*, when given) into one summary.

    *items* are display strings for the newly dropped conversation
    intervals ("Question: …\\nAnswer: …" for report pairs, "role: text"
    for free-form messages), oldest first.
    """
    parts: list[str] = []
    if existing:
        parts.append(f"Existing summary:\n{existing}")
    parts.append("Conversation:\n" + "\n".join(items))
    body = "\n\n".join(parts)
    fold = ("Fold the existing summary into the new one — the result is a "
            "single summary. ") if existing else ""
    return (
        f"Summarize the earlier conversation so it can serve as context for "
        f"later questions, in {language}. Keep the questions asked, the key "
        f"facts of the answers (names, numbers, decisions) and any running "
        f"thread. {fold}"
        f"Be concise (under {DIGEST_MAX_CHARS} characters). "
        f"Output only the summary.\n\n{body}"
    )


def summarize(
    llm: object,
    language: str,
    existing: str | None,
    items: list[str],
) -> str | None:
    """One LLM call → the merged summary; ``None`` on any failure.

    The digest is internal: no streaming, no usage tracking — a failure
    simply means the caller falls back to the plain drop.
    """
    if not items:
        return existing
    try:
        text = llm.complete(DIGEST_SYSTEM,  # type: ignore[attr-defined]
                            digest_prompt(language, existing, items))
    except Exception:
        return None
    text = (text or "").strip()
    if not text:
        return None
    if len(text) > DIGEST_MAX_CHARS:
        text = text[:DIGEST_MAX_CHARS] + " …"
    return text


def rolling_digest(
    llm: object,
    language: str,
    digest: dict | None,
    items: list[str],
    drop_count: int,
) -> tuple[dict | None, bool]:
    """Fold the newly dropped interval into *digest*; ``(digest, ok)``.

    *items* is the whole conversation (display strings, oldest first) and
    *drop_count* how many leading items the fit dropped this turn.  When
    the digest already covers at least *drop_count* items there is
    nothing new to fold (``ok=True``).  Otherwise the newly dropped
    interval is summarised and folded; a failing summary returns the old
    digest with ``ok=False`` — the caller then falls back to the plain
    drop + notice.
    """
    if drop_count <= 0:
        return digest, True
    covered = digest["covered"] if digest else 0
    if covered >= drop_count:
        return digest, True  # nothing new dropped (the budget may have grown)
    newly = items[covered:drop_count]
    merged = summarize(llm, language, digest["text"] if digest else None, newly)
    if merged is None:
        return digest, False
    return {"text": merged, "covered": drop_count}, True