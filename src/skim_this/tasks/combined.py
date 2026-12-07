"""Single-call summary + key points prompt and parser.

Asks the model for a JSON object with ``summary``, ``keypoints``, and
``title`` keys, then provides ``parse`` to validate and extract those
fields from the model's free-form reply.
"""

from __future__ import annotations

import json

from skim_this.tasks import sizes
from skim_this.tasks.replies import extract_json_object

import re

# A single prompt that asks for BOTH summary and key points
# in a structured JSON format.  Used when a single LLM call is
# preferred (faster, cheaper) at the possible expense of quality
# in one or both sections.
EXAMPLE: str = json.dumps(
    {
        "summary": "This video discusses X. Key facts are Y. "
                    "The conclusion is Z.",
        "keypoints": [
            "\u2022 Point about topic A.",
            "\u2022 Point about topic B.",
            "\u2022 Point about topic C.",
        ],
        "title": "Translated title in output language",
    },
    ensure_ascii=False,
    indent=2,
)


def parse(text: str) -> tuple[str, list[str], str] | None:
    """Parse a JSON response into (summary, keypoints, title).

    Uses :func:`extract_json_object` for the JSON extraction, then
    extracts the ``summary``, ``keypoints``, and ``title`` fields.

    Returns (summary, keypoints_list, title) or None on parse failure.
    """
    raw = extract_json_object(text)
    if raw is None:
        return None

    try:
        summary = str(raw.get("summary", "")).strip()
    except Exception:
        return None

    raw_kp = raw.get("keypoints")

    # Support both list-of-strings and string (single bullet).
    if raw_kp is None:
        raw_kp = []
    elif isinstance(raw_kp, str):
        raw_kp = [line.strip() for line in raw_kp.splitlines() if line.strip()]
    elif not isinstance(raw_kp, list):
        return None

    try:
        keypoints_list = [
            re.sub(r"^[•\-*]\s*", "", str(p)).strip()
            for p in raw_kp
            if str(p).strip()
        ]
    except Exception:
        return None

    # Extract translated title (optional field).
    translated_title = ""
    raw_title = raw.get("title")
    if raw_title is not None:
        translated_title = str(raw_title).strip()

    if summary or keypoints_list or translated_title:
        return summary, keypoints_list, translated_title
    return None

    if summary or keypoints_list:
        return summary, keypoints_list
    return None


def build_prompt(
    language: str,
    title: str,
    description: str,
    transcript: str,
    size: str = "l",
) -> str:
    """Build a combined summary + keypoints prompt in JSON format.

    The model returns a single JSON object with ``summary``,
    ``keypoints``, and ``title`` keys.  Used by the single-call approach.
    """
    sentence_range = sizes.SENTENCES.get(size, "3")
    point_count = sizes.POINTS.get(size, "5-6")
    return (
        f"Write a video summary and extract key points from the "
        f"following video in {language}.\n"
        f"Return a valid JSON object with these exact keys:\n"
        '  - "summary": one paragraph, '
        f'{sentence_range} sentences, '
        "short and clear, no headings/markdown/bullets.\n"
        '  - "keypoints": a list of '
        f'{point_count} bullet points, '
        "each one short (≤25 words), starting with '• '.\n"
        '  - "title": the video title translated into '
        f'{language} (leave blank if the original title is already in '
        f'{language}).\n\n'
        "Output ONLY valid JSON — no explanation, no code fences, "
        "no markdown wrapping, nothing else.\n\n"
        "Example output format (do not include this text):\n"
        + EXAMPLE + "\n\n"
        f"Video title: {title}\n"
        f"Description: {description}\n"
        f"Transcript:\n{transcript}"
    )
