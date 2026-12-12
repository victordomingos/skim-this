"""One-call video analysis prompt and parser.

Asks the model for sentiment, tone, rhythm, structure and clarity
analysis in a structured JSON format, then provides ``parse`` to
validate and extract only the requested dimensions.
"""

from __future__ import annotations

import json

from skim_this.tasks.replies import extract_json_object

# The ``*_label``/``label_display`` fields (5d) carry the enum value
# translated to the report language: the enums stay English (they drive the
# scales' positions), the labels are what the page shows.  The example keeps
# them equal to the enums — the prompt says they are translated.
EXAMPLE: str = json.dumps(
    {
        "sentiment": {
            "overall": 0.5,
            "label": "positive",
            "label_display": "positive",
            "notes": "The video has an optimistic tone about the topic.",
        },
        "tone": {
            "formality": "casual",
            "formality_label": "casual",
            "register": "journalistic",
            "register_label": "journalistic",
            "features": ["informal language", "direct address"],
            "confidence": 0.8,
        },
        "rhythm": {
            "pacing": "moderate",
            "pacing_label": "moderate",
            "rhetorical_devices": ["repetition", "rhetorical questions"],
        },
        "structure": {
            "outline": ["hook", "context", "main arguments", "demonstration", "wrap-up"],
            "closure": "delivers",
            "closure_label": "delivers",
            "notes": "The video follows a clear plan and the ending pays it off.",
        },
        "clarity": {
            "level": "clear",
            "level_label": "clear",
            "notes": "Sentences are short and well formed; jargon is explained.",
            "examples": ["plain-language explanation of jargon", "step-by-step demo"],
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
    raw = extract_json_object(text)
    if raw is None:
        return None

    return parse_object(raw, dimensions)


def parse_object(
    raw: dict[str, object],
    dimensions: list[str],
) -> dict[str, object]:
    """Validate an already-extracted analysis object (see ``parse``).

    The caller holds the dict — e.g. salvaged from a reply that was cut
    off mid-JSON (``replies.salvage_json_object``) — and the same
    validation runs over it.
    """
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
            # label_display (5d): free text — the label value in the report
            # language; kept as-is (no table: the LLM translates it)
            ld = s.get("label_display")
            if isinstance(ld, str) and ld.strip():
                validated["label_display"] = ld.strip()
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
            # formality_label / register_label (5d): free text, the enum
            # value in the report language
            fl = t.get("formality_label")
            if isinstance(fl, str) and fl.strip():
                validated["formality_label"] = fl.strip()
            # register
            rg = t.get("register")
            if rg in ("journalistic", "academic", "colloquial",
                       "persuasive", "narrative"):
                validated["register"] = rg
            rl = t.get("register_label")
            if isinstance(rl, str) and rl.strip():
                validated["register_label"] = rl.strip()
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
            # pacing_label (5d): free text, the pacing value in the report
            # language
            pl = r.get("pacing_label")
            if isinstance(pl, str) and pl.strip():
                validated["pacing_label"] = pl.strip()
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

    # ── Structure validation ───────────────────────────────────
    if "structure" in dimensions and raw.get("structure"):
        st = raw["structure"]
        if isinstance(st, dict):
            validated: dict[str, object] = {}
            # outline: the plan's moves, in order (free text, non-empty)
            ol = st.get("outline")
            if isinstance(ol, list):
                moves = [m.strip() for m in ol if isinstance(m, str) and m.strip()]
                if moves:
                    validated["outline"] = moves
            # closure: must be one of the allowed values
            cl = st.get("closure")
            if cl in ("delivers", "partial", "missing"):
                validated["closure"] = cl
            # closure_label (5d): free text, the closure value in the report
            # language
            clb = st.get("closure_label")
            if isinstance(clb, str) and clb.strip():
                validated["closure_label"] = clb.strip()
            # notes: arbitrary text, kept as-is if present
            stn = st.get("notes")
            if isinstance(stn, str) and stn.strip():
                validated["notes"] = stn.strip()
            if validated:
                result["structure"] = validated

    # ── Clarity validation ─────────────────────────────────────
    if "clarity" in dimensions and raw.get("clarity"):
        c = raw["clarity"]
        if isinstance(c, dict):
            validated: dict[str, object] = {}
            # level: must be one of the allowed values
            lv = c.get("level")
            if lv in ("very clear", "clear", "mixed", "unclear"):
                validated["level"] = lv
            # level_label (5d): free text, the level value in the report
            # language
            lvb = c.get("level_label")
            if isinstance(lvb, str) and lvb.strip():
                validated["level_label"] = lvb.strip()
            # notes: arbitrary text, kept as-is if present
            cn = c.get("notes")
            if isinstance(cn, str) and cn.strip():
                validated["notes"] = cn.strip()
            # examples: list of text strings only (drop non-strings)
            cex = c.get("examples")
            if isinstance(cex, list):
                text_examples = [
                    e for e in cex if isinstance(e, str) and e.strip()
                ]
                if text_examples:
                    validated["examples"] = text_examples
            if validated:
                result["clarity"] = validated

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
    (``sentiment``, ``tone``, ``rhythm``, ``structure``, ``clarity``).
    The example shows all five so the model knows the schema.
    """
    # Build the "Each requested key must be present" section based on
    # the requested dimensions (not the full example).
    keys_section = ""
    if "sentiment" in dimensions:
        keys_section += (
            '  - "sentiment": {\n'
            '      "overall": number from -1 to 1,\n'
            '      "label": "positive", "neutral" or "negative",\n'
            f'      "label_display": the "label" value translated to {language},\n'
            '      "notes": short text notes\n'
            "    }\n"
        )
    if "tone" in dimensions:
        keys_section += (
            '  - "tone": {\n'
            '      "formality": "very casual", "casual", "neutral", "formal" or '
            '"academic",\n'
            f'      "formality_label": the formality value translated to {language},\n'
            '      "register": "journalistic", "academic", "colloquial", '
            '"persuasive" or "narrative",\n'
            f'      "register_label": the register value translated to {language},\n'
            '      "features": list of short text features,\n'
            '      "confidence": number from 0 to 1\n'
            "    }\n"
        )
    if "rhythm" in dimensions:
        keys_section += (
            '  - "rhythm": {\n'
            '      "pacing": "slow", "moderate", "fast", "staccato" or '
            '"flowing",\n'
            f'      "pacing_label": the pacing value translated to {language},\n'
            '      "rhetorical_devices": list of short text devices\n'
            "    }\n"
        )
    if "structure" in dimensions:
        keys_section += (
            '  - "structure": {\n'
            '      "outline": list of short moves in order (hook, context, '
            'arguments, demonstration, wrap-up…),\n'
            '      "closure": "delivers", "partial" or "missing",\n'
            f'      "closure_label": the closure value translated to {language},\n'
            '      "notes": short text notes on the plan\n'
            "    }\n"
        )
    if "clarity" in dimensions:
        keys_section += (
            '  - "clarity": {\n'
            '      "level": "very clear", "clear", "mixed" or "unclear",\n'
            f'      "level_label": the level value translated to {language},\n'
            '      "notes": short text notes on how well formed the speech is,\n'
            '      "examples": list of short examples (clear or unclear bits)\n'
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
        'Every "label_display" and "*_label" field carries the corresponding '
        f"enum value translated to {language}; the enum fields themselves "
        "stay in English.\n\n"
        "Output ONLY valid JSON — no explanation, no code fences, "
        "no markdown wrapping, nothing else.\n\n"
        "Example output format (do not include this text):\n"
        + filtered_json + "\n\n"
        f"Video title: {title}\n"
        f"Description: {description}\n"
        f"Transcript:\n{transcript}"
    )
