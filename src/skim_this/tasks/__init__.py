"""Task modules: summary, keypoints, combined, questions, analysis, replies.

Each module exports a ``build_prompt`` that produces the text sent to
the model.  ``system_prompt`` returns the system text every task uses.
"""

from __future__ import annotations


def system_prompt(language: str) -> str:
    return (
        f"Respond in {language}. Do not output chain-of-thought reasoning "
        f"or thinking tokens; provide the final answer directly."
    )
