"""Video summary prompt.

Builds a prompt asking the model to write exactly one paragraph summary
with a size-dependent sentence count (1 to 5 sentences, depending on
``--size``).
"""

from __future__ import annotations

from skim_this.tasks import sizes


def build_prompt(
    language: str,
    title: str,
    description: str,
    transcript: str,
    size: str = "l",
) -> str:
    """Build the SUMMARY prompt with a size-dependent sentence count.

    ``size`` is one of ``xs``, ``s``, ``m``, ``l``, ``xl``.  When
    omitted (or unknown) defaults to ``"l"``.
    """
    sentence_desc = sizes.SENTENCES.get(size, "3")
    return (
        "Write exactly ONE paragraph summary in {language} about the "
        f"following {sentence_desc.strip().replace('-', ' to ')}-sentence "
        "video summary.\n"
        "Rules:\n"
        f"  - Exactly {sentence_desc} sentences.\n"
        "  - Keep sentences short and clear (no long compound sentences).\n"
        "  - Do not include unrelated content — focus only on the "
        "video's main topic.\n"
        "  - One paragraph, no headings, no markdown, no bullet points.\n"
        "  - No alternative options or variations — just the final "
        "summary.\n"
        "  - No thinking process, no meta-commentary, no greetings.\n"
        "  - Output ONLY the summary text, nothing else.\n\n"
        "Video title: {title}\n"
        "Description: {description}\n"
        "Transcript:\n{transcript}"
    ).format(
        language=language,
        title=title,
        description=description,
        transcript=transcript,
    )
