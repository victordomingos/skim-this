"""Translate the video title into the requested output language.

A single-purpose, pure prompt/parser pair: the model receives the
original title and the target language, and replies with the translated
title only (no quotes, no explanation).  Used by the pipeline when the
transcript language differs from the output language, so the header can
show ``Title: <translated>`` above the channel line.
"""

from __future__ import annotations


def build_prompt(title: str, language: str) -> str:
    """Build a prompt that asks for the title translated into *language*.

    The model must reply with the translated title only — nothing else.
    """
    return (
        f"Translate this video title into {language}.\n"
        "Reply with ONLY the translated title — no quotes, no explanation, "
        "no markdown.\n\n"
        f"Title: {title}"
    )


def parse(reply: str) -> str:
    """Return the translated title from *reply*, or "" when unusable.

    Strips surrounding whitespace and quotes; a blank reply yields "".
    """
    if not reply:
        return ""
    text = reply.strip()
    # Drop a wrapping pair of quotes, if present.
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'«»":
        text = text[1:-1].strip()
    return text