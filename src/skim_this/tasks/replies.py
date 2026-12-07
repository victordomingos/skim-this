"""Read model replies: extract JSON objects from free-form text.

This module provides ``extract_json_object``, which finds a JSON object
in a model's free-form reply, handling common LLM output issues like
code fences, leading text, trailing text, and BOM characters, and
``complete_objects``, which finds every complete JSON object in a reply
that was cut off (so a cut reply keeps the entries it holds).
"""

from __future__ import annotations


def extract_json_object(text: str) -> dict[str, object] | None:
    """Extract a JSON object from *text*, handling common LLM output issues.

    Handles:
    - Fenced code blocks (```json ... ```) with or without a newline
      after the fence tag.
    - Text before the JSON: tries every ``{`` position with
      ``json.JSONDecoder.raw_decode``, using the first valid parse.
    - Text after the JSON: ``raw_decode`` stops at the value boundary,
      so trailing text is naturally ignored (even if it contains ``}``).
    - Braces inside JSON strings are handled correctly by the parser.
    - BOM or whitespace: stripped from the start.

    Returns a ``dict`` or ``None`` when no valid JSON object is found.
    """
    import json as _json

    cleaned = text.strip()
    if not cleaned:
        return None

    # Strip fenced code blocks: ```json ... ``` or just ``` ... ```.
    if cleaned.startswith("```"):
        newline_pos = cleaned.find("\n")
        if newline_pos != -1:
            cleaned = cleaned[newline_pos + 1 :]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3].strip()
            elif cleaned.endswith("```json"):
                cleaned = cleaned[:-7].strip()
        else:
            rest = cleaned[3:]  # skip ```
            if rest.startswith("json"):
                cleaned = rest[4:]  # skip "json"
            else:
                cleaned = rest  # just ```

    # Strip leading BOM / whitespace.
    cleaned = cleaned.lstrip("\ufeff ").lstrip()

    # Find the JSON by trying every ``{`` position with raw_decode.
    dec = _json.JSONDecoder()
    result: dict[str, object] | None = None
    pos = 0
    while True:
        brace_pos = cleaned.find("{", pos)
        if brace_pos == -1:
            break
        try:
            result, end_pos = dec.raw_decode(cleaned, brace_pos)
            break  # first successful parse wins
        except _json.JSONDecodeError:
            pos = brace_pos + 1

    if result is None:
        return None
    if not isinstance(result, dict):
        return None
    return result


def complete_objects(text: str) -> list[dict[str, object]]:
    """Every complete JSON object in *text*, left to right.

    Scans for ``{`` positions and tries ``json.JSONDecoder.raw_decode`` at
    each one.  A read object is kept and the scan goes on after its end,
    so the objects inside it are not listed again; a ``{`` that does not
    start a complete value is skipped.  Only dicts are returned.  Nothing
    here raises.
    """
    import json as _json

    dec = _json.JSONDecoder()
    objects: list[dict[str, object]] = []
    pos = 0
    while True:
        brace_pos = text.find("{", pos)
        if brace_pos == -1:
            break
        try:
            value, end_pos = dec.raw_decode(text, brace_pos)
        except _json.JSONDecodeError:
            pos = brace_pos + 1
            continue
        if isinstance(value, dict):
            objects.append(value)
        pos = end_pos
    return objects
