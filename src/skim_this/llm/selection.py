"""Model selection helpers.

Scoring, partial matching, text-model choice and probing.
Imported by :func:`skim_this.llm.make_llm` and the CLI.

Public names: ``score_model``, ``candidate_models``, ``select_text_model``,
``resolve_model``, ``NoModelError``.
Private (stays internal): ``_match_partial_model``,
``_resolve_model_from_candidates`` — the tests patch these.
"""

from __future__ import annotations

import httpx
import re
import subprocess
import sys
from typing import Any

from skim_this.llm.base import LlmError
from skim_this.llm.openai_http import OpenAiCompatibleLlm
from skim_this.llm.providers import available_providers
from skim_this.llm.providers.base import Provider


# ── Scoring helper (extracted from _match_partial_model / _resolve_model_from_candidates) ──


def score_model(name: str) -> tuple[int, int, int, int, float]:
    """Score a model name for partial matching preference.

    Returns a 5-tuple: (moe, speculative, mtp, quant, size_in_B).
    Higher values indicate higher preference.  Size is the 5th
    element and acts as a tiebreaker — when all other scores are
    equal, the larger model wins (e.g. 22B > 1.7B).
    """
    n = name.lower()

    # 1. MOE (Multi-Layer Expert) — highest priority.
    #    Detects: "moe", "expert", "a3b" (Qwen MoE),
    #    "a4b" (Gemma MoE), and "8x7" / "7x8" etc. (Mixtral-style
    #    MoE: N×M where N>1 experts with M B parameters).
    moe = 100 if (
        "moe" in n
        or "expert" in n
        or "a3b" in n
        or "a4b" in n
        or re.search(r"\d+x\d+[bB]", n)
    ) else 0

    # 2. Splash or dFlash — speculative decoding optimisations.
    #    Splash is listed first by the user.
    splash = 90 if "splash" in n else 0
    dflash = 85 if "dflash" in n else 0
    speculative = max(splash, dflash)

    # 3. MTP (Multi-Token Prediction) — prefer over no spec decoding.
    mtp = 80 if "mtp" in n else 0

    # 4. Quantization: 8, 6, 5, 4-bit (in that order of preference).
    #    Match only explicit quantization tags: `q8`, `q4`, `q5`, `q6`,
    #    or `8-bit`, `4-bit`, etc.  Do NOT match digits that are part
    #    of version numbers (e.g. `qwen3.8` is version 3.8, not q8).
    q8 = 70 if (
        re.search(r"\bq8\b", n) or re.search(r"\b8-bit\b", n)
    ) else 0
    q6 = 60 if (
        re.search(r"\bq6\b", n) or re.search(r"\b6-bit\b", n)
    ) else 0
    q5 = 50 if (
        re.search(r"\bq5\b", n) or re.search(r"\b5-bit\b", n)
    ) else 0
    q4 = 40 if (
        re.search(r"\bq4\b", n) or re.search(r"\b4-bit\b", n)
    ) else 0

    # If no quantisation found, default to 4-bit (score 40).
    quant = max(q8, q6, q5, q4, 40)  # 40 = default to 4-bit

    # 5. Model size — bigger models win when everything else ties.
    m = re.search(r"(\d+(?:\.\d+)?)b", n)
    size = float(m.group(1)) if m else 0.0

    return (moe, speculative, mtp, quant, size)


def candidate_models(partial: str, names: list[str]) -> list[str]:
    """Return candidates matching *partial*, sorted by preference.

    Matching is a case-insensitive substring match.  The *partial*
    string is stripped of leading/trailing whitespace first.

    Filters out embedding-only, "draft", and "dflash" models.

    Ordering:
    1. Exact matches first (case-insensitive): the full name equals
       *partial*, or the part after the last ``/`` equals *partial*.
    2. Then all other matches by :func:`score_model` descending.
    3. In ties, by the server listing order (stable sort).

    Returns an empty list when no models match.
    """
    partial_lower = partial.strip().lower()

    # Filter: exclude embedding-only, "draft", and "dflash" models.
    filtered = [
        n for n in names
        if "embed" not in n.lower()
        and "text-embedding" not in n.lower()
        and "draft" not in n.lower()
        and "dflash" not in n.lower()
    ]

    # Find all models that contain the partial string as a substring.
    matches = [name for name in filtered if partial_lower in name.lower()]
    if not matches:
        return []

    # Separate exact matches from substring matches.
    # Exact: the full name equals *partial* (case-insensitive),
    # or the part after the last '/' equals *partial* (case-insensitive).
    exact: list[str] = []
    other: list[str] = []
    for name in matches:
        stripped = name.strip()
        if (
            stripped.lower() == partial_lower
            or stripped.rsplit("/", 1)[-1].lower() == partial_lower
        ):
            exact.append(name)
        else:
            other.append(name)

    # Sort exact by server order (stable), then scored others by score.
    exact.sort(key=lambda n: names.index(n))
    other.sort(key=score_model, reverse=True)

    return exact + other


# ── Model selection heuristics ------------------------------------------------

# Patterns that identify a reasoning/thinking model — these
# output their chain-of-thought monologue before the answer,
# which is useless for summarisation.
_REASONING_SUFFIXES: tuple[str, ...] = (
    "splash", "dflash", "draft", "reason", "think",
    "rlhf", "dpo",
)

# Patterns that identify a non-reasoning (inference-only) model.
# Matches: ``-instruct-mlx``, ``-instruct-2512-mlx``, any model ending
# in ``-mlx`` that also contains ``instruct`` somewhere.
_NON_REASONING_SUFFIX: str = "-instruct-mlx"
# Also match "instruct" + anything + "-mlx" (handles versioned names).
_NON_REASONING_PATTERN: str = r"instruct.*-mlx"


def select_text_model(
    names: list[str],
    *,
    prefer_loaded: bool = False,
) -> str | None:
    """Pick a suitable text model from a list of available models.

    When *prefer_loaded* is True, uses whatever text model is already
    loaded (LM Studio keeps one model in memory at a time).
    Otherwise prefers **non-reasoning** models (those with
    ``-instruct-mlx`` in the name).  Only falls back to reasoning
    models when no non-reasoning alternative exists.
    """
    if not names:
        return None

    # KEY FIX: When only one model is listed, it IS the loaded model.
    # Use it directly regardless of size — the user explicitly loaded it.
    if prefer_loaded and len(names) == 1:
        # Skip if it's embedding-only (edge case).
        if "embed" in names[0].lower() or "text-embedding" in names[0].lower():
            return None
        return names[0]

    # When prefer_loaded is True but multiple models listed, return the
    # first text model (whatever is "loaded" in LM Studio).  This avoids
    # the old behavior of re-scoring and picking a different model.
    if prefer_loaded:
        # Return the first model from the list (whatever is loaded
        # in LM Studio).  Don't skip reasoning models — the user
        # loaded this model on purpose.  If it is a reasoning model,
        # the provider will extract ``reasoning_content`` for us.
        return names[0] if names else None

    # Keyword hints (higher is more desirable).
    text_keywords = (
        "qwen", "llama", "gemma", "mistral", "phi",
        "mixtral", "dolphin", "deepseek", "yi",
    )

    scored: list[tuple[int, int, str]] = []  # (score, non_reasoning: 0/1, name)

    for name in names:
        # Skip embedding-only models
        if "embed" in name.lower() or "text-embedding" in name.lower():
            continue

        # Skip reasoning / thinking models.
        if any(s in name.lower() for s in _REASONING_SUFFIXES):
            continue

        score = 0
        for kw in text_keywords:
            if kw in name.lower():
                score += 10
        # Bigger models tend to have higher numbers (7B > 3B).
        m = re.search(r"(\d+(?:\.\d+)?)b", name.lower())
        if m:
            score += int(float(m.group(1)))

        # Prefer non-reasoning models (higher tuple wins first).
        non_reasoning = (
            1
            if _NON_REASONING_SUFFIX in name
            or re.search(_NON_REASONING_PATTERN, name)
            else 0
        )
        scored.append((score, non_reasoning, name))

    if not scored:
        return None

    # Prefer non-reasoning models FIRST (higher non_reasoning wins),
    # then by score (keyword + size).
    # Sort by (non_reasoning DESC, score DESC).  Non-reasoning models
    # are always preferred; when the best non-reasoning option is
    # tiny (< 5 B), fall back to the best reasoning model instead.
    scored.sort(key=lambda t: (t[1], t[0]), reverse=True)
    top = scored[0]
    # If the best non-reasoning model is tiny, prefer the best
    # overall model (which may be a reasoning one).
    if top[1] == 1 and top[0] < 5:
        return scored[1][2] if len(scored) > 1 else top[2]
    return top[2]


def _match_partial_model(
    partial: str,
    names: list[str],
) -> str | None:
    """Resolve a partial model identifier to an exact model name.

    Delegates to :func:`candidate_models` and returns the first
    candidate, or ``None`` when the list is empty.
    """
    candidates = candidate_models(partial, names)
    return candidates[0] if candidates else None


def _resolve_model_from_candidates(
    partial: str,
    names: list[str],
    base_url: str,
    api_key: str,
    *,
    timeout: int = 120,
    probe: bool = True,
) -> tuple[str | None, str | None, str | None]:
    """Try candidate models (in preference order) until one works.

    When *partial* matches multiple models, some may be draft heads or
    MTP auxiliary models that cause LM Studio to return a 400 Bad
    Request.  This function tries each candidate one by one by sending
    a minimal, bounded (``max_completion_tokens=1``)
    ``/chat/completions`` request and uses the first that responds
    with a valid (``4xx`` excluded) response.

    The budget per probe is *timeout* (the full request timeout, not a
    short one): a probe for a model that is not yet loaded makes the
    server load it, which can take minutes — and that load is exactly
    what the real request needs, so waiting for it is prepaid, not
    wasted.  A probe that times out means the server is still loading;
    further probes are skipped (they would request loading a different
    model and interrupt this one).

    When *probe* is ``False``, no network request is made — the first
    candidate from :func:`candidate_models` is returned directly.
    This is used for the ``openai`` provider where probing wastes
    money (every candidate costs one POST).

    Returns ``(matched, last_error, fallback)``:

    - *matched*: the first working model name, or ``None``;
    - *last_error*: the server's error message from the last rejected
      probe (or ``None``) so the caller can fail fast with the
      server's own diagnosis;
    - *fallback*: the candidate to use when no probe succeeded — the
      one whose load is in flight (a probe that timed out) when there
      is one, else the best-scoring candidate (all probes rejected or
      unreachable).  ``None`` when every probe was definitively
      rejected — the caller should fail fast instead.
    """
    candidates = candidate_models(partial, names)
    if not candidates:
        return None, None, None

    # Fast path: no probing — return the first candidate from
    # candidate_models (already ordered correctly).
    if not probe:
        return candidates[0], None, None

    # Probe the candidates in candidate_models order.
    # max_completion_tokens=1 keeps the probe bounded once the model
    # is up — a reasoning model without it would generate a long
    # answer.  The per-probe budget is the full request timeout: when
    # the model is not yet loaded, the server loads it on demand and
    # holds the request, so a short budget would interrupt the load
    # and the next probe would request loading a different model.
    payload: dict[str, Any] = {
        "model": "",  # placeholder — replaced per candidate
        "messages": [{"role": "user", "content": "hi"}],
        "max_completion_tokens": 1,
    }

    last_error: str | None = None
    pending: str | None = None
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        for candidate in candidates:
            payload["model"] = candidate
            try:
                resp = client.post(
                    "/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                # Non-4xx = working model.  4xx (400 Bad Request) means
                # the server doesn't recognize this model as a target
                # (it may be a draft/MTP head) or refused to load it
                # (insufficient resources).
                if resp.status_code < 400:
                    return candidate, None, None
                last_error = (
                    OpenAiCompatibleLlm._error_detail(resp)
                    or f"HTTP {resp.status_code}"
                )
            except httpx.TimeoutException:
                # The server accepted the request and is loading the
                # model, but the load outlasted the budget.  Stop
                # probing: requesting another model would interrupt
                # this load.  Use the candidate whose load is in
                # flight — the actual request will ride the same load.
                pending = candidate
                break
            except Exception:  # connection error, server down, etc.
                continue  # try next candidate

    if pending is not None:
        return None, last_error, pending
    if last_error is not None:
        # Every probe was definitively rejected — the caller should
        # fail fast with the server's own diagnosis.
        return None, last_error, None
    return None, None, candidates[0]


# ── NoModelError (now public, subclass of LlmError) -----------------------------

class NoModelError(LlmError):
    """Raised when no model can be resolved."""


# ── Machine RAM and model size (auto-load for loading providers) ----------------

#: Fraction of the machine's RAM a model may occupy: the rest is left
#: for the OS, the KV cache and everything else.
RAM_BUDGET_FRACTION = 0.8
#: Size overhead on top of the raw weights (runtime, KV cache, rounding
#: of the quantisation container) — multiplied into the estimate.
SIZE_OVERHEAD = 1.3

#: Bytes per parameter, by quantisation bit width (descending, so the
#: first hit is the highest tag present — the same rule as
#: :func:`score_model`).
_QUANT_BYTES_PER_PARAM: tuple[tuple[int, float], ...] = (
    (8, 1.05),
    (6, 0.85),
    (5, 0.70),
    (4, 0.55),
    (3, 0.42),
    (2, 0.30),
)


def host_total_ram() -> int | None:
    """The machine's total physical memory in bytes, or ``None`` when
    it cannot be determined (unsupported platform, or the probe
    failed)."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True, text=True, timeout=5,
            )
            if out.returncode == 0:
                return int(out.stdout.strip())
        except Exception:
            return None
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) * 1024
        except Exception:
            return None
    return None


def estimate_model_bytes(name: str) -> float | None:
    """Rough in-memory size of *name*, in bytes.

    The size comes from the same ``Nb`` pattern as :func:`score_model`
    and the quantisation from its tags (``q4`` / ``4-bit`` …).  A model
    without a recognisable size returns ``None`` (the caller keeps it —
    it cannot be excluded); without a quantisation tag, 4-bit is
    assumed, matching the default in :func:`score_model`.
    """
    n = name.lower()
    m = re.search(r"(\d+(?:\.\d+)?)b", n)
    if not m:
        return None
    size = float(m.group(1))
    per_param = None
    for bits, cost in _QUANT_BYTES_PER_PARAM:
        if re.search(rf"\bq{bits}\b", n) or re.search(rf"\b{bits}-bit\b", n):
            per_param = cost
            break
    if per_param is None:
        per_param = 0.55  # no tag: assume 4-bit
    return size * 1e9 * per_param * SIZE_OVERHEAD


# ── Auto-pick for providers that can load models (LM Studio) -------------------


def _pick_for_loadable(
    provider: Provider,
    names: list[str],
    base: str,
) -> str | None:
    """Auto-pick for a provider that can load models.

    *Something in memory wins* — what the user loaded is what they want
    (never a blind first pick from the download list).  When nothing is
    loaded, pick from the downloaded models, dropping the ones the
    machine's RAM cannot hold (see :func:`host_total_ram` and
    :func:`estimate_model_bytes`).

    Returns the model to open, or ``None`` to let the caller fall back
    to the classic behaviour (only when it cannot tell what is loaded).
    Raises :class:`NoModelError` with an actionable message when the
    server is reachable but no model can be used.
    """
    loaded = provider.loaded_models()
    if loaded is None:
        return None

    if loaded:
        auto = select_text_model(loaded)
        if auto:
            return auto

    usable = [
        n for n in names
        if "embed" not in n.lower() and "text-embedding" not in n.lower()
    ]
    if not usable:
        if names:
            # Same message as the classic path (the tests pin it).
            raise NoModelError(
                f"No text-capable models loaded on the server at "
                f"{base}.\n"
                f"  Available (embedding-only): {names}\n"
                f"  Load a text model or specify one with --model."
            )
        return None

    ram = host_total_ram()
    budget = ram * RAM_BUDGET_FRACTION if ram else None
    if budget is None:
        fitted = list(usable)
    else:
        fitted = [
            n for n in usable
            if (est := estimate_model_bytes(n)) is None or est <= budget
        ]

    pick = select_text_model(fitted)
    if pick is None:
        if not fitted:
            raise NoModelError(
                f"No downloaded model fits in RAM at {base}.\n"
                f"  Downloaded: {', '.join(usable)}\n"
                f"  This machine has {ram / 2**30:.1f} GB of RAM; even the "
                f"smallest text model needs more.\n"
                f"  Download a smaller model, or specify one that fits "
                f"with --model."
            )
        # Everything that fits is a reasoning/speculative head, not a
        # chat model.
        raise NoModelError(
            f"No usable text model on the server at {base}.\n"
            f"  Downloaded: {', '.join(usable)}\n"
            f"  Specify a usable model with --model."
        )
    return pick


# ── Main resolution function ---------------------------------------------------

def resolve_model(
    provider: Provider,
    model: str | None,
    *,
    timeout: int = 120,
) -> str:
    """Resolve the model name to open.

    Parameters
    ----------
    provider : Provider
        The provider object (already constructed).
    model : str | None
        The model name from CLI, or ``None`` for auto-detection.
    timeout : int
        Request timeout used for probing.

    Returns
    -------
    str
        The model name to open.

    Raises
    ------
    NoModelError
        When no model can be resolved.
    """
    # Providers without a server (mlx) go through the registry.
    if not provider.capabilities.has_server:
        if not model:
            raise NoModelError(
                f"Provider '{provider.name}' requires --model "
                f"(or LLM_MODEL env var). Example: skim -p {provider.name} -m "
                f"mlx-community/Qwen2.5-0.5B-Instruct-4bit <url>"
            )
        return model

    # "custom" path: requires an explicit model, no listing.
    if provider.name == "custom":
        if not model:
            raise NoModelError(
                f"Provider '{provider.name}' requires --model "
                f"(or LLM_MODEL env var)."
            )
        return model

    # Normal providers: query the server, match / probe.
    base = provider.base_url
    names = provider.list_models()

    if model:
        # User provided a model — try partial matching + probing.
        try:
            if names:
                matched, last_error, fallback = (
                    _resolve_model_from_candidates(
                        model, names, base, provider.api_key, timeout=timeout,
                        probe=provider.capabilities.can_probe,
                    )
                )
                if matched:
                    return matched
                if fallback is not None:
                    # No probe succeeded, but a candidate should be
                    # used: either the server is still loading the
                    # model (a probe that outlasted the budget — the
                    # real request will ride the in-flight load) or
                    # the server never answered (use the best-scoring
                    # full ID rather than the ambiguous partial name
                    # the user typed).
                    return fallback
                if last_error:
                    # The server listed models but rejected every
                    # candidate (typical: nothing loaded in LM Studio).
                    # Fail now with the server's own diagnosis instead
                    # of only failing after the transcript work.
                    raise NoModelError(
                        f"Model '{model}' is not usable on the server "
                        f"at {base}:\n  {last_error}\n"
                        f"  Load a text model in the server, or specify "
                        f"a loaded model with --model."
                    )
        except NoModelError:
            raise
        except Exception:
            pass  # server unreachable — fall through

        # Server unreachable or empty list: user provided a model,
        # so use it directly (same as the old code's fall-through).
        return model

    # No model was provided: try to auto-select.  A provider that can
    # load models (LM Studio) gets a pick based on what is really in
    # memory and on the machine's RAM — not the first entry of the
    # download list, which can be a draft/speculative head.
    auto_model = (
        _pick_for_loadable(provider, names, base)
        if provider.capabilities.can_load_models
        else None
    )
    if auto_model is None:
        auto_model = select_text_model(names, prefer_loaded=True)
    if names:
        if auto_model:
            return auto_model
        # Server is reachable but no text-capable models loaded
        raise NoModelError(
            f"No text-capable models loaded on the server at "
            f"{base}.\n"
            f"  Available (embedding-only): {names}\n"
            f"  Load a text model or specify one with --model.",
        )

    # Server unreachable or no models loaded, no user model.
    # Section 3: which message depends on whether the provider needs API key.
    if provider.capabilities.needs_api_key:
        raise NoModelError(
            f"No model specified for provider '{provider.name}'.\n"
            f"  Available providers: {', '.join(available_providers())}\n"
            f"  Usage: skim -p {provider.name} -m <model-name> <url>\n"
            f"  Or:    LLM_MODEL=<name> skim -p {provider.name} <url>",
        )
    # Local providers (LM Studio, Ollama, MTPLX) — no API key needed.
    raise NoModelError(
        f"Could not reach the server at {base}.\n"
        f"  Is {provider.name.title()} running?\n"
        f"  Available providers: {', '.join(available_providers())}\n"
        f"  Usage: skim -p {provider.name} -m <model-name> <url>",
    )
