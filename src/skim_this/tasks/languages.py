"""Language code → full name mapping.

Moved from ``skim_this.cli`` (lines 43–149).  The LLM itself
understands virtually any language — this map only exists to pass
the *full name* to the prompt so the model knows which language
to use.  Missing codes fall through to the raw code in
``resolve_language_name`` (LLM may still work).
"""

from __future__ import annotations

LANGUAGES: dict[str, str] = {
    # European (large & medium languages)
    "en": "English",
    "pt": "European Portuguese",
    "pt-br": "Brazilian Portuguese",
    "pt-pt": "European Portuguese",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "ru": "Russian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "zh-cn": "Simplified Chinese",
    "zh-tw": "Traditional Chinese",
    "ar": "Arabic",
    "hi": "Hindi",
    "tr": "Turkish",
    "sv": "Swedish",
    "da": "Danish",
    "no": "Norwegian",
    "fi": "Finnish",
    "el": "Greek",
    "cs": "Czech",
    "hu": "Hungarian",
    "ro": "Romanian",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "ms": "Malay",
    "he": "Hebrew",
    "uk": "Ukrainian",
    "bg": "Bulgarian",
    "hr": "Croatian",
    "sk": "Slovak",
    "sr": "Serbian",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "et": "Estonian",
    "sl": "Slovenian",
    # Iberian minority languages
    "ca": "Catalan",
    "eu": "Basque",
    "gl": "Galician",
    "an": "Aragonese",
    "ast": "Asturian (Bable)",
    "oc": "Occitan",
    "lad": "Ladino (Judaeo-Spanish)",
    # Portuguese Creoles
    "mwl": "Mirandese",
    # South American
    "gn": "Guarani",
    # African (Bantu — LLMs can handle these)
    "kmb": "Quimbundu",
    "kg": "Kikongo (Kongo)",
    "sw": "Swahili",
    "am": "Amharic",
    "yo": "Yoruba",
    "ig": "Igbo",
    "zu": "Zulu",
    "xh": "Xhosa",
    "af": "Afrikaans",
    # Classical / historical
    "la": "Latin",
    "sa": "Sanskrit",
    "grc": "Ancient Greek",
    "egy": "Egyptian (Hieroglyphic)",
    "hsb": "Upper Sorbian",
    "dsb": "Lower Sorbian",
    # Central Asian
    "kk": "Kazakh",
    "ky": "Kyrgyz",
    "uz": "Uzbek",
    "mn": "Mongolian",
    "my": "Burmese",
    "km": "Khmer",
    "lo": "Lao",
    # South Asian
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "kn": "Kannada",
    "ml": "Malayalam",
    "si": "Sinhala",
    "ne": "Nepali",
    "ur": "Urdu",
    "pa": "Punjabi",
    # Turkic & Caucasus
    "az": "Azerbaijani",
    "ka": "Georgian",
    "hy": "Armenian",
    # Others
    "sq": "Albanian",
    "be": "Belarusian",
    "is": "Icelandic",
    "ga": "Irish",
    "cy": "Welsh",
    "mt": "Maltese",
    "tl": "Tagalog",
    "fil": "Filipino",
}


def resolve_language_name(code: str) -> str:
    """Convert a 2/3-letter ISO 639 code to its English name.

    Falls back to the raw code when no mapping exists (the LLM
    may still understand it).
    """
    code_lower = code.strip().lower().replace("_", "-")
    return LANGUAGES.get(code_lower, code)


def same_language(a: str | None, b: str | None) -> bool:
    """Return True when *a* and *b* refer to the same language.

    Both arguments may be a code (``"en"``, ``"pt-BR"``) or a full
    name (``"English"``, ``"European Portuguese"``).  Empty inputs are
    never the same language.  A region suffix on *a* (``"es-419"``)
    falls back to its base code (``"es"`` → ``"Spanish"``).
    """
    if not a or not b:
        return False
    a_norm = a.strip().lower().replace("_", "-")
    b_norm = b.strip().lower().replace("_", "-")
    if a_norm == b_norm:
        return True
    # Resolve both sides to a canonical name when possible.
    a_name = LANGUAGES.get(a_norm)
    b_name = LANGUAGES.get(b_norm)
    if a_name and a_name.lower() == b_norm:
        return True
    if b_name and b_name.lower() == a_norm:
        return True
    if a_name and b_name and a_name.lower() == b_name.lower():
        return True
    # Region-suffix fallback: "es-419" → base "es" → "Spanish".
    if "-" in a_norm:
        base = a_norm.split("-", 1)[0]
        if LANGUAGES.get(base, "").lower() == b_norm:
            return True
    if "-" in b_norm:
        base = b_norm.split("-", 1)[0]
        if LANGUAGES.get(base, "").lower() == a_norm:
            return True
    return False


# ── lightweight question-language detector ────────────────────────────────────

# Language-specific **function words** (articles, prepositions, pronouns,
# conjunctions) that rarely cross language boundaries.  Content words
# (like "cerebro" / "energia") are intentionally omitted because they
# overlap across Romance languages.  A word must be ≥ 3 characters.
_WORD_VOCAB: dict[str, frozenset[str]] = {
    "Spanish": frozenset({
        "que", "del", "los", "las", "sus", "cual", "cuyo",
        "esta", "luego", "hace", "dijo", "tiene", "sobre", "desde",
        "uno", "una", "unas", "muy", "por", "pero", "mas",
        "todas", "ninguna", "alguna", "ambas", "tanta", "tanta",
        "mucha", "mucha", "tantas", "muchas", "porque", "porqué", "quien", "aqui",
        "es", "eso", "eso", "mismo", "dormir", "dormir", "importante", "fascinante",
        "es", "el", "el", "los",
    }),
    "French": frozenset({
        "que", "les", "des", "ces", "une", "pas",
        "est", "et", "tout", "avec", "mais", "dans",
        "plus", "aussi", "entre", "vous", "elle",
        "tant", "tant", "trop", "trop", "beaucoup",
        "celui", "celle", "ceux", "celles", "pourquoi", "laquelle", "lequel",
    }),
    "German": frozenset({
        "dass", "dem", "den", "der", "des", "die", "das",
        "ich", "ist", "nur", "auch", "nicht",
        "oder", "wenn", "wie", "sehr", "nach",
        "so", "viel", "solche", "solche", "keine",
    }),
    "Italian": frozenset({
        "dei", "delle", "del", "dai", "dallo", "della",
        "dello", "dalle", "perche", "perch", "anche",
        "tutto", "questo", "quello", "questa", "quelle",
        "molta", "molte", "tanta", "tante", "tanti", "cervello", "consuma", "energia",
    }),
    "Portuguese": frozenset({
        "que", "do", "da", "no", "na", "seu", "sua",
        "seus", "suas", "muito", "ainda", "tambem",
        "como", "mas", "mais", "isso", "esse",
        "uma", "umas", "um", "uns", "pelo",
        "pela", "num", "numa", "nesse", "nessa",
        "tanta", "tantas", "muita", "muitas", "muito", "porque", "porqué", "quem", "aqui", "por",
        "humano", "fascinante", "humano", "humano", "brasileiro", "brasileiro",
        # 2026-12-16: PT-specific inflections/function words (the user's
        # short questions — "em que língua estou a falar?" — scored 1, the
        # shared "que", and fell back to English).  "estava" (ES) and
        # "lingua" (IT) are excluded: they cross the boundary.
        "estou", "estao", "falar", "fala", "voce", "entao", "nao",
    }),
    "Dutch": frozenset({
        "het", "zijn", "zijn", "zijn", "zijn",
        "en", "is", "in", "van", "voor", "met",
        "maar", "niet", "ook", "een", "dat",
    }),
    "Polish": frozenset({
        "ktory", "ktora", "ktore", "tego", "tego",
        "swoim", "swoja", "swoje", "czy", "czy",
        "ze", "nie", "na", "do", "by",
    }),
    "Turkish": frozenset({
        "bir", "bu", "bu", "bu", "bu",
        "mi", "mu", "ki", "de", "da",
        "ile", "ama", "daha", "cok", "iki",
    }),
}
# Japanese and Korean are detected by script, not by a romaji word vocab:
# their romanised function words ("o", "de", "no", "a", "e"…) are the same
# tokens as Portuguese/Spanish ones, and a Portuguese question like
# "Qual o modelo de canivete mostrado no vídeo?" scored higher as Japanese
# than as Portuguese — the chat answered in Japanese (user, 2026-12-07).


def _strip_accents(text: str) -> str:
    """Remove accent marks so 'é' → 'e', 'ñ' → 'n', etc."""
    import unicodedata
    return unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode("ascii")


def _detect_question_language(text: str) -> str | None:
    """Detect the language of a short text by matching high-frequency words.

    Accents and punctuation are stripped before matching (so
    "porqué" matches "porqué" and "energia?" matches "energia").
    Returns the full language name (e.g. "Spanish") or ``None`` if no
    language reached the threshold.
    """
    if not text:
        return None
    # Scripts first: kana is Japanese, hangul is Korean.  Their romaji
    # function words overlap with Portuguese/Spanish and used to be in the
    # vocab, misclassifying Portuguese questions as Japanese (2026-12-07).
    for ch in text:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF:  # kana
            return "Japanese"
        if 0x1100 <= code <= 0x11FF or 0xAC00 <= code <= 0xD7AF:
            return "Korean"
    import string
    # Strip punctuation and accents
    cleaned = _strip_accents(text).translate(str.maketrans("", "", string.punctuation))
    words = frozenset(w.lower() for w in cleaned.split())
    # Collect all scores.  When scores are tied between Portuguese and
    # Spanish, prefer Portuguese: "por" + "que" (separate words) is a
    # Portuguese question form (Spanish writes "porqué" as one word).
    all_scores: dict[str, int] = {}
    for lang, vocab in _WORD_VOCAB.items():
        all_scores[lang] = len(words & vocab)
    max_score = max(all_scores.values(), default=0)
    if max_score >= 2:
        # Find all languages that tied for the top score.
        best_languages = [l for l, s in all_scores.items() if s == max_score]
        if len(best_languages) == 2 and {"Spanish", "Portuguese"} <= set(best_languages):
            if "por" in words and "que" in words:
                best_name = "Portuguese"
            else:
                best_name = "Spanish"  # "porqué" (one word) = Spanish
        else:
            best_name = best_languages[0]
    else:
        best_name = None
    return best_name
