"""One-call video analysis prompt and parser.

Asks the model for sentiment, tone, and/or rhythm analysis in a
structured JSON format, then provides ``parse`` to validate and
extract only the requested dimensions.
"""

from __future__ import annotations

import json

from skim_this.tasks.replies import extract_json_object

EXAMPLE: str = json.dumps(
    {
        "sentiment": {
            "overall": 0.5,
            "label": "positive",
            "notes": "The video has an optimistic tone about the topic.",
        },
        "tone": {
            "formality": "casual",
            "register": "journalistic",
            "features": ["informal language", "direct address"],
            "confidence": 0.8,
        },
        "rhythm": {
            "pacing": "moderate",
            "rhetorical_devices": ["repetition", "rhetorical questions"],
        },
    },
    ensure_ascii=False,
    indent=2,
)


def parse(
    text: str,
    dimensions: list[str],
) -> dict[str, object] | None:
    """Parse and validate an analysis JSON response.

    Extracts the JSON object, then validates only the requested
    dimensions.  Invalid fields are removed; a dimension with no
    valid fields becomes ``None``.

    Returns a dict mapping dimension names to their validated
    sub-dicts (or ``None``), or ``None`` when no valid JSON was
    found.
    """
    import json as _json

    raw = extract_json_object(text)
    if raw is None:
        return None

    # Build the result dict with None for each requested dimension.
    result: dict[str, object] = {d: None for d in dimensions}

    # ── Sentiment validation ───────────────────────────────────
    if "sentiment" in dimensions and raw.get("sentiment"):
        s = raw["sentiment"]
        if isinstance(s, dict):
            validated: dict[str, object] = {}
            # overall: must be a number (not bool) in [-1, 1]
            ov = s.get("overall")
            if isinstance(ov, (int, float)) and not isinstance(ov, bool):
                if -1 <= ov <= 1:
                    validated["overall"] = ov
            # label: must be one of the allowed labels
            lb = s.get("label")
            if lb in ("positive", "neutral", "negative"):
                validated["label"] = lb
            # notes: arbitrary text, kept as-is if present
            nt = s.get("notes")
            if isinstance(nt, str) and nt.strip():
                validated["notes"] = nt.strip()
            if validated:
                result["sentiment"] = validated

    # ── Tone validation ────────────────────────────────────────
    if "tone" in dimensions and raw.get("tone"):
        t = raw["tone"]
        if isinstance(t, dict):
            validated: dict[str, object] = {}
            # formality
            fm = t.get("formality")
            if fm in ("very casual", "casual", "neutral", "formal", "academic"):
                validated["formality"] = fm
            # register
            rg = t.get("register")
            if rg in ("journalistic", "academic", "colloquial",
                       "persuasive", "narrative"):
                validated["register"] = rg
            # features: list of text strings only (drop non-strings)
            ft = t.get("features")
            if isinstance(ft, list):
                text_features = [
                    f for f in ft if isinstance(f, str) and f.strip()
                ]
                if text_features:
                    validated["features"] = text_features
            # confidence: number (not bool) in [0, 1]
            cf = t.get("confidence")
            if isinstance(cf, (int, float)) and not isinstance(cf, bool):
                if 0 <= cf <= 1:
                    validated["confidence"] = cf
            if validated:
                result["tone"] = validated

    # ── Rhythm validation ──────────────────────────────────────
    if "rhythm" in dimensions and raw.get("rhythm"):
        r = raw["rhythm"]
        if isinstance(r, dict):
            validated: dict[str, object] = {}
            # pacing
            pc = r.get("pacing")
            if pc in ("slow", "moderate", "fast", "staccato", "flowing"):
                validated["pacing"] = pc
            # rhetorical_devices: list of text strings only (drop non-strings)
            rd = r.get("rhetorical_devices")
            if isinstance(rd, list):
                text_devices = [
                    d for d in rd if isinstance(d, str) and d.strip()
                ]
                if text_devices:
                    validated["rhetorical_devices"] = text_devices
            if validated:
                result["rhythm"] = validated

    return result


def build_prompt(
    language: str,
    title: str,
    description: str,
    transcript: str,
    dimensions: list[str],
) -> str:
    """Build an analysis prompt for the LLM.

    Requests a JSON object with **only** the requested dimensions
    (``sentiment``, ``tone``, ``rhythm``).  The example shows all
    three so the model knows the schema.
    """
    # Build the "Each requested key must be present" section based on
    # the requested dimensions (not the full example).
    keys_section = ""
    if "sentiment" in dimensions:
        keys_section += (
            '  - "sentiment": {\n'
            '      "overall": number from -1 to 1,\n'
            '      "label": "positive", "neutral" or "negative",\n'
            '      "notes": short text notes\n'
            "    }\n"
        )
    if "tone" in dimensions:
        keys_section += (
            '  - "tone": {\n'
            '      "formality": "very casual", "casual", "neutral", "formal" or '
            '"academic",\n'
            '      "register": "journalistic", "academic", "colloquial", '
            '"persuasive" or "narrative",\n'
            '      "features": list of short text features,\n'
            '      "confidence": number from 0 to 1\n'
            "    }\n"
        )
    if "rhythm" in dimensions:
        keys_section += (
            '  - "rhythm": {\n'
            '      "pacing": "slow", "moderate", "fast", "staccato" or '
            '"flowing",\n'
            '      "rhetorical_devices": list of short text devices\n'
            "    }\n"
        )
    # Build a filtered example showing only the requested dimensions.
    example_dict = json.loads(EXAMPLE)
    filtered_example: dict[str, object] = {}
    for d in dimensions:
        item = example_dict.get(d)
        if item is not None:
            filtered_example[d] = item
    filtered_json = json.dumps(filtered_example, ensure_ascii=False, indent=2)

    return (
        f"Analyze the following video in {language}. "
        "Return a valid JSON object with the requested analysis keys.\n\n"
        f"Requested keys: {json.dumps(dimensions)}\n\n"
        f"Each requested key must be present:\n"
        f"{keys_section}\n"
        "Output ONLY valid JSON — no explanation, no code fences, "
        "no markdown wrapping, nothing else.\n\n"
        "Example output format (do not include this text):\n"
        + filtered_json + "\n\n"
        f"Video title: {title}\n"
        f"Description: {description}\n"
        f"Transcript:\n{transcript}"
    )
