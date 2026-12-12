"""Pure building blocks for chapter summaries: blocks, groups, prompt, parser.

Item 26c's pipeline asks the model for a one- or two-sentence summary of
each YouTube chapter.  This module provides the pure pieces that pipeline
uses: the block of one chapter (:func:`chapter_block`), the packing of
consecutive chapters into requests that fit a character budget
(:func:`group_chapters`), the prompt for one such request
(:func:`build_prompt`) and the parser for the model's JSON reply
(:func:`parse`).  A chapter left without a summary by a cut group reply
gets one plain-text request of its own: the prompt for that request
(:func:`build_single_prompt`) and the parser for its plain-text reply
(:func:`parse_single`).  It does no I/O: no LLM client, no CLI, no network.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from skim_this.render.common import format_timestamp
from skim_this.tasks.replies import complete_objects, extract_json_object

# The maximum number of sentences in each chapter summary: one or two.
MAX_SENTENCES = 2


def chapter_block(index: int, title: str, start: float, end: float, text: str) -> str:
    """Build the block of one chapter: a heading line, then its caption text.

    The heading is ``Chapter {index}: {title} ({start}–{end})`` with the
    times rendered by :func:`format_timestamp` and the en dash between
    them, followed by a newline and the (already normalized) caption text.
    Only f-strings are used, so braces in the title survive untouched.
    """
    return f"Chapter {index}: {title} ({format_timestamp(start)}–{format_timestamp(end)})\n{text}"


def group_chapters(blocks: Sequence[str], budget: int) -> list[list[int]]:
    """Pack consecutive chapters into groups of at most *budget* characters.

    *blocks* are chapter blocks (see :func:`chapter_block`), numbered
    1-based in the order given.  A block joins the current group, separated
    by a blank line, while the joined group stays within *budget* characters;
    otherwise it starts a new group.  A block longer than the budget is a
    group on its own and is never cut.

    Returns the groups as lists of chapter numbers; ``[]`` for no blocks.
    A budget of 0 or less raises ``ValueError``.
    """
    if budget <= 0:
        raise ValueError(f"budget must be a positive integer, got {budget}")
    if not blocks:
        return []

    groups: list[list[int]] = []
    current: list[int] = []
    length = 0
    for number, block in enumerate(blocks, start=1):
        block_len = len(block)
        if block_len > budget:
            # Longer than the budget: a group on its own, never cut.
            if current:
                groups.append(current)
                current, length = [], 0
            groups.append([number])
            continue
        added = block_len if not current else 2 + block_len  # + blank line
        if current and length + added > budget:
            groups.append(current)
            current, length = [number], block_len
        else:
            current.append(number)
            length += added
    if current:
        groups.append(current)
    return groups


def build_prompt(*, language: str, title: str, description: str, blocks: Sequence[str]) -> str:
    """Build the prompt asking for a short summary of each chapter.

    The prompt asks the model to summarize each chapter in *language*, in at
    most ``MAX_SENTENCES`` sentences, and to reply with only a JSON object
    holding one entry per chapter, using the chapter numbers shown; the
    expected shape is shown as an example (built with ``json.dumps``).
    The title is inserted verbatim and the description is trimmed to 300
    characters; an empty or blank description leaves its line out.  F-strings
    only, never ``str.format``, so braces in user text survive untouched.
    The prompt ends with a blank line and the blocks joined by blank lines,
    so it ends with the last block.
    """
    example = json.dumps(
        {"chapters": [{"index": 1, "summary": "…", "translated_title": "…"}]},
        ensure_ascii=False,
    )
    header: list[str] = [
        "You are given the chapters of a video transcript.",
        f"Summarize each chapter in {language}, in at most {MAX_SENTENCES} sentences.",
        f"Also give each chapter's title translated into {language} as translated_title; "
        "leave it out when it would be the same as the original title.",
        f"Return only a JSON object with one entry per chapter, using the chapter numbers shown, shaped like {example}.",
        f"Video title: {title}",
    ]
    desc = description.strip()[:300]
    if desc:
        header.append(f"Description: {desc}")
    prompt = "\n".join(header)
    if blocks:
        prompt += "\n\n" + "\n\n".join(blocks)
    return prompt


def parse(reply: str, indices: Sequence[int]) -> dict[int, tuple[str, str | None]]:
    """Parse the model reply into ``{chapter index: (summary, translated_title)}``.

    The JSON object is found with :func:`extract_json_object`.  A reply whose
    object has a ``chapters`` list is read as before; a reply whose object has
    a ``chapters`` key that is not a list gives ``{}``.  Otherwise — no object
    at all, or an object without that key (a reply cut off mid-list: the
    object found is only the first inner entry) — the entries are taken from
    :func:`complete_objects`, so a cut reply keeps the complete entries it
    holds.  An entry is kept when it is an object with a usable ``index`` — an
    int, or a string of digits, that is one of the requested *indices* (a bool
    or a float is not an index) — and a non-empty string ``summary``
    (stripped).  The first entry for an index wins; everything else is
    ignored, without raising.  The second tuple element is the entry's
    ``translated_title`` (plan item 6a) when it is a non-empty string
    (stripped), else ``None`` — the field is optional: replies without it
    parse exactly as before.
    """
    wanted = set(indices)
    data = extract_json_object(reply)
    if data is None or "chapters" not in data:
        # No object, or an object without that key (a reply cut off
        # mid-list): keep the complete entries it holds.
        entries: list[Any] = complete_objects(reply)
    else:
        chapters = data["chapters"]
        if not isinstance(chapters, list):
            return {}
        entries = chapters
    result: dict[int, tuple[str, str | None]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        if isinstance(index, str):
            if not index.isascii() or not index.isdigit():
                continue
            index = int(index)
        elif not isinstance(index, int) or isinstance(index, bool):
            continue
        if index not in wanted or index in result:
            continue
        summary = entry.get("summary")
        if not isinstance(summary, str):
            continue
        summary = summary.strip()
        if not summary:
            continue
        translated = entry.get("translated_title")
        if not isinstance(translated, str):
            translated = None
        else:
            translated = translated.strip() or None
        result[index] = (summary, translated)
    return result


def build_single_prompt(*, language: str, title: str, block: str) -> str:
    """Build the plain-text prompt asking for the summary of one chapter.

    The prompt gives the model the single chapter *block* (see
    :func:`chapter_block`) and asks it to summarize it in *language*, in at
    most ``MAX_SENTENCES`` sentences, replying with the summary only, as
    plain text — no JSON, so there is nothing to fail when reading the
    reply back.  The title and the block are inserted verbatim; f-strings
    only, never ``str.format``, so braces in user text survive untouched.
    """
    return (
        "You are given one chapter of a video transcript.\n"
        f"Summarize it in {language}, in at most {MAX_SENTENCES} sentences.\n"
        "Reply with the summary only, as plain text.\n"
        f"Video title: {title}\n"
        "\n"
        f"{block}"
    )


def parse_single(reply: str) -> str:
    """Parse the plain-text reply for one chapter into its summary, or ``""``.

    Surrounding whitespace is removed, and a code fence is dropped: the
    opening line (with or without a tag) and a closing line of only the
    fence.  A reply that then starts with ``{`` is read with
    :func:`extract_json_object`: its ``summary`` string (stripped), else the
    ``summary`` of the first entry of its ``chapters`` list (stripped), else
    ``""``.  Any other reply is text: whitespace runs become one space, and
    one pair of surrounding double quotes is removed.  Never raises.
    """
    text = reply.strip()
    lines = text.splitlines()
    if len(lines) > 1 and lines[0].startswith("```") and lines[-1].strip() == "```":
        text = "\n".join(lines[1:-1]).strip()
    if text.startswith("{"):
        data = extract_json_object(text)
        if isinstance(data, dict):
            summary = data.get("summary")
            if isinstance(summary, str):
                return summary.strip()
            chapters = data.get("chapters")
            if isinstance(chapters, list) and chapters:
                first = chapters[0]
                if isinstance(first, dict):
                    summary = first.get("summary")
                    if isinstance(summary, str):
                        return summary.strip()
            return ""
    text = " ".join(text.split())
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    return text
