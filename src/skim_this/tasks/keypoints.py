"""Key points bullet extraction and prompt.

Extracts bullet points from model replies (lines starting with •, -,
or *) and splits to sentences when no bullets are found.
"""

from __future__ import annotations

import re

from skim_this.tasks import sizes


def parse(text: str) -> list[str]:
    """Parse model reply into a list of bullet-point strings.

    With bullets: extracts lines starting with a bullet marker
    (•, - or *), stripping the marker.
    Without bullets: splits text by common sentence boundaries.
    """
    # Bullet lines first
    bullet_lines = [
        re.sub(r"^[•\-*]\s*", "", line).strip()
        for line in text.splitlines()
        if re.match(r"^\s*[•\-*]", line)
    ]

    if bullet_lines:
        return bullet_lines

    # No bullets found: split by common sentence boundaries
    sentences = re.split(r"(?<=\.)\s+", text.strip())
    return [s.strip() for s in sentences if s.strip()]


def build_prompt(
    language: str,
    title: str,
    description: str,
    transcript: str,
    size: str = "l",
) -> str:
    """Build the KEYPOINTS prompt with a size-dependent point count."""
    point_count = sizes.POINTS.get(size, "5-6")
    return (
        f"Extract {point_count} key points from the following video in "
        f"{language}.\n"
        "Write each point on its own line, starting with '• '.\n"
        f"Each point must be ONE short sentence — no more than 25 words.\n"
        "Do not write paragraphs — only bullet points.\n"
        "No thinking process, no meta-commentary, no greetings.\n\n"
        "Video title: {title}\n"
        "Description: {description}\n"
        "Transcript:\n{transcript}"
    ).format(
        language=language,
        title=title,
        description=description,
        transcript=transcript,
    )
