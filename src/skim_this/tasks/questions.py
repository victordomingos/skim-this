"""Open-ended question-answering prompt.

Builds a prompt that asks the model to answer a question about the video
content in the requested language, short and direct.  Also provides
the multi-turn context builder for follow-up conversations (task 08).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class QAPair:
    """One question–answer pair for multi-turn follow-ups.

    Used by :func:`api.follow_up` to carry conversation history.
    """

    question: str
    answer: str


def build_context(
    language: str,
    title: str,
    description: str,
    transcript_text: str | None,
) -> tuple[str, str]:
    """Build the stable base context for multi-turn follow-ups.

    Returns ``(system_text, user_text)`` where *system_text* is the
    language-specific system prompt and *user_text* describes the
    source: title, description and the transcript when there is
    one.  The user text is deterministic: same inputs → same bytes,
    independent of the question — message-list callers keep the
    same prefix across turns, so prompt caches hit.

    *transcript_text* is included as given; the caller fits it to
    the model context first (:func:`skim_this.llm.budget.fit_transcript`).
    When there is no transcript, only title and description are included.
    """
    system_text = (
        f"Answer questions about the content in "
        f"{language}. Be concise and direct (1-3 sentences, or a "
        "short list if the question asks for a list). If the "
        "content does not contain the answer, state that "
        "clearly instead of guessing. No meta-commentary, no "
        "greetings."
    )
    user_text = f"Video title: {title}\n"
    if description:
        user_text += f"Description: {description}\n"
    if transcript_text:
        user_text += f"Transcript:\n{transcript_text}\n"
    # Source kind is implicit (YouTube by default) — future tasks
    # may add explicit source_kind to the user text.
    return system_text, user_text


def build_prompt(
    language: str,
    title: str,
    description: str,
    transcript: str,
    question: str,
    facts: list[str] | None = None,
    previous: Sequence[tuple[str, str]] = (),
    digest: str | None = None,
) -> str:
    """Build a question prompt for the LLM.

    The question goes **after** the transcript.  The model is asked
    to answer in the requested language, short and direct (1–3
    sentences, or a short list if the question asks for a list).
    If the source does not contain the answer, say so instead of
    inventing.  No meta-commentary.

    *facts* (2026-12-11) are computed figures the app knows and the
    transcript does not carry (e.g. the overall speaking pace); they go
    between the transcript and the question so an answer about them starts
    from the app's number.

    *previous* (2026-12-12) are earlier ``(question, answer)`` turns,
    most recent last, rendered between the facts and the question so a
    follow-up keeps the conversation's context (the report chat sends the
    pairs that fit the model context — :func:`skim_this.llm.budget.fit_chat_history`).

    *digest* (2026-12-12, Área 33 Fase D) is the internal rolling summary
    of the turns that no longer fit — rendered before *previous* as
    "earlier conversation"; never shown to the user.
    """
    facts_text = ""
    if facts:
        facts_text = ("Context facts:\n"
                      + "\n".join(f"- {f}" for f in facts)
                      + "\n\n")
    digest_text = ""
    if digest:
        digest_text = f"Summary of earlier conversation:\n{digest}\n\n"
    history_text = ""
    if previous:
        parts = [f"Question {i}: {q}\nAnswer {i}: {a}"
                 for i, (q, a) in enumerate(previous, start=1)]
        history_text = "Previous conversation:\n" + "\n\n".join(parts) + "\n\n"
    return (
        f"Answer the following question about the video in "
        f"{language}. Be concise and direct (1-3 sentences, or a "
        "short list if the question asks for a list). If the "
        "video content does not contain the answer, state that "
        "clearly instead of guessing. No meta-commentary, no "
        "greetings.\n\n"
        f"Video title: {title}\n"
        f"Description: {description}\n"
        f"Transcript:\n{transcript}\n\n"
        f"{facts_text}"
        f"{digest_text}"
        f"{history_text}"
        f"Question: {question}"
    )
