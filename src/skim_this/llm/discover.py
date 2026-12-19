"""Find a running LLM server when none was chosen (34), and list the running
ones for the web GUI (38b).

Probes, one after the other, in a fixed order: LM Studio (``:1234``),
MTPLX (``:8000``), Ollama (``:11434``), and — only on macOS 27 or
later — ``fm serve`` (``:1976``).  Each probe asks the provider which
models it has *loaded* right now (a single ``GET`` —
``OpenAiCompatibleProvider.loaded_models`` and its overrides).  The
first server with a loaded model wins; nothing after it is asked.

**Never load a model** — LM Studio is a shared server, and discovery
must not surprise it.  The one exception, decided by the user on
2026-11-10: when no server has a loaded model but Ollama runs with
downloaded models, ``discover`` returns Ollama with the first
downloaded model that is not an embedding and ``loads=True`` — Ollama
will load it on the first request (this can take a while).  LM Studio
is never loaded.

**49** — when LM Studio runs with downloaded models but none loaded,
``discover`` lists the downloaded ones via ``list_models()`` and returns
the first non-embedding model with ``loads=True`` — the caller
(cli/jobs) explicitly loads it before the first pipeline call.  Ollama
already loads on first request; LM Studio must be loaded explicitly.

``Found`` is a frozen dataclass: the winning ``provider``,
``base_url`` and ``model`` (the first loaded one; for ``fm serve``,
``system`` when it is listed, else the first), ``loads`` (the
last-resort flag), ``max_chars`` (``10000`` for ``fm serve``, else
``None``) and a one-line ``note`` for stderr (``None`` when LM Studio
is used).  When no server is usable, ``discover`` raises
:class:`NoServerFound` (a :class:`LlmError`) whose text is the whole
message.

**41** — ``server_max_chars(base_url)`` returns ``10000`` when *base_url*
is ``fm serve``'s (host ``127.0.0.1`` or ``localhost``, port ``1976``, any
path), else ``None``.  ``discover`` and ``cli`` / ``jobs`` use it so the
limit applies regardless of whether the server is discovered or chosen by
hand.

**38b** — ``RunningServer`` is a frozen dataclass: ``provider``, ``label``,
``base_url`` and ``loaded`` (a tuple of the model names the server reports
loaded).  ``running_servers(*, http=None, timeout=1.0, macos="auto")`` asks
the three candidates other than ``fm serve`` — LM Studio, MTPLX and Ollama,
in that order — each with its ``loaded_models`` (one ``GET``; never a load,
never Ollama's list of downloaded models), and lists what runs: a server
that does not answer (``None``) is left out, one that answers with nothing
loaded is listed with ``loaded == ()``.  On macOS 27 or later, ``fm serve``
is asked last and listed when it has loaded models.  The client is handled
like ``discover``'s: an injected one is used for every request and left
open; otherwise its own (with *timeout*, ``trust_env=False``) is made and
closed.
"""

from __future__ import annotations

import platform
import re
from dataclasses import dataclass

import httpx

from skim_this.llm.base import LlmError
from skim_this.llm.providers import Provider, get_provider
from skim_this.llm.selection import NoModelError, pick_for_loadable


class NoServerFound(LlmError):
    """Raised when no local LLM server with a loaded model is found."""


@dataclass(frozen=True)
class Found:
    """The server ``discover`` settled on (see the module docstring)."""

    provider: str
    base_url: str
    model: str
    loads: bool = False
    max_chars: int | None = None
    note: str | None = None


@dataclass(frozen=True)
class RunningServer:
    """A running server as ``running_servers`` finds it (38b)."""

    provider: str
    label: str
    base_url: str
    loaded: tuple[str, ...] = ()


# The candidates, in probe order: (provider, label, port).  The port
# appears in the "tried" line of the failure message only.
_CANDIDATES: tuple[tuple[str, str, int], ...] = (
    ("lmstudio", "LM Studio", 1234),
    ("mtplx", "MTPLX", 8000),
    ("ollama", "Ollama", 11434),
    ("custom", "fm serve", 1976),
)

#: Provider names in probe order (from ``_CANDIDATES``).
DISCOVERY_PROVIDERS: tuple[str, ...] = tuple(c[0] for c in _CANDIDATES)

_FM_SERVE_URL = "http://127.0.0.1:1976/v1"

# One line per server that runs without a loaded model.
_RUNNING_LINES: dict[str, str] = {
    "LM Studio": "LM Studio is running but no model is loaded: "
                 "load one in the app, or: lms load <model>",
    "MTPLX": "MTPLX is running but reports no model.",
    "Ollama": "Ollama is running but has no model: ollama pull qwen3:8b",
    "fm serve": "fm serve is running but lists no model.",
}

_START_LINES: tuple[str, ...] = (
    "Start one of them:",
    "  LM Studio  install the app (lmstudio.ai), download a model, "
    "start the server: lms server start",
    "  Ollama     install it (ollama.com), then: "
    "ollama pull qwen3:8b && ollama serve",
)
_APPLE_LINE = "  Apple      with Apple Intelligence on: fm serve"
_CHOOSE_LINE = "Or choose one: skim -p <provider> -m <model> URL   (skim --help)"


def server_max_chars(base_url: str | None) -> int | None:
    """Return 10 000 when *base_url* is ``fm serve``'s (host 127.0.0.1 or
    localhost, port 1976, any path), else ``None``."""
    if not base_url:
        return None
    # Match host 127.0.0.1 or localhost, port 1976, any path.
    if re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost):1976(?:/.*)?", base_url):
        return 10000
    return None


def discover(
    *,
    http: httpx.Client | None = None,
    macos: str | None = "auto",
    timeout: float = 1.0,
) -> Found:
    """Find a running local LLM server (see the module docstring).

    *http* — an injected ``httpx.Client`` used for every request and
    left open; when ``None``, ``discover`` makes its own client (with
    *timeout*, ``trust_env=False`` — a proxy in the environment must
    not catch ``localhost``) and closes it.  *macos* — the macOS
    version text (``"27.2"``), ``None`` off macOS, ``"auto"`` =
    ``platform.mac_ver()``; only on macOS 27 or later is ``fm serve``
    asked.  *timeout* — the per-request budget in seconds (default
    ``1``).

    Returns :class:`Found`; raises :class:`NoServerFound` when nothing
    is usable.
    """
    if macos == "auto":
        macos = platform.mac_ver()[0]
    new_macos = _macos_major(macos) >= 27
    candidates = [c for c in _CANDIDATES if new_macos or c[0] != "custom"]

    own = http is None
    client = http if http is not None else httpx.Client(
        trust_env=False, timeout=timeout,
    )

    try:
        states: list[tuple[str, Provider, list[str] | None]] = []
        for index, (name, label, _port) in enumerate(candidates):
            provider = get_provider(
                name,
                base_url=_FM_SERVE_URL if name == "custom" else None,
                http=client,
            )
            models = provider.loaded_models(timeout=timeout)  # type: ignore[attr-defined]
            states.append((label, provider, models))
            if models:
                note = None
                if index > 0:
                    parts = [
                        f"{s_label} is not running" if s_models is None
                        else f"{s_label} has no model loaded"
                        for s_label, _provider, s_models in states[:-1]
                    ]
                    parts.append(f"using {label} ({_pick_model(name, models)}).")
                    note = "; ".join(parts)
                return Found(
                    name,
                    provider.base_url,  # type: ignore[arg-type]
                    _pick_model(name, models),
                    max_chars=server_max_chars(provider.base_url),
                    note=note,
                )

        # No server has a loaded model.  The exception to the
        # never-load rule: Ollama runs with downloaded models — it
        # will load the first of them on the first request.
        for label, provider, models in states:
            if label == "Ollama" and models is not None:
                downloaded = provider.list_models()
                model = next(
                    (n for n in downloaded if "embed" not in n.lower()),
                    None,
                )
                if model is not None:
                    return Found(
                        "ollama",
                        provider.base_url,  # type: ignore[arg-type]
                        model,
                        loads=True,
                        note=(
                            f"No model is loaded; Ollama will load "
                            f"{model} first (this can take a while)."
                        ),
                    )

        # 49: LM Studio also runs with downloaded models.  When it reports
        # no model loaded, name one to load — picked the way auto-selection
        # picks (RAM budget + hierarchy), never the blind first entry: the
        # download list can start with a speculative head the server refuses
        # to load standalone (user report, 2026-12-19 — an alphabetical
        # dflash2@bf16 draft won the cold fallback and the run died while
        # the user's real model sat downloaded a few entries later).
        for label, provider, models in states:
            if label == "LM Studio" and models is not None and len(models) == 0:
                downloaded = provider.list_models()  # type: ignore[attr-defined]
                try:
                    model = pick_for_loadable(
                        provider, downloaded, provider.base_url,  # type: ignore[arg-type]
                    )
                except NoModelError:
                    model = None  # nothing usable — fall through to NoServerFound
                if model is not None:
                    return Found(
                        "lmstudio",
                        provider.base_url,  # type: ignore[arg-type]
                        model,
                        loads=True,
                        max_chars=server_max_chars(provider.base_url),
                        note=(
                            f"No model is loaded; loading "
                            f"{model}."
                        ),
                    )

        raise NoServerFound(_message(states, candidates, new_macos))
    finally:
        if own:
            client.close()


def running_servers(
    *,
    http: httpx.Client | None = None,
    timeout: float = 1.0,
    macos: str | None = "auto",
) -> list[RunningServer]:
    """List the running local LLM servers and the models each has loaded (38b).

    Asks LM Studio, MTPLX and Ollama — the first three of the candidates, in
    that order — each with its ``loaded_models``: one ``GET`` per server,
    never a load, never Ollama's list of downloaded models.  A server that
    does not answer (``None``) is left out; one that answers with nothing
    loaded is listed with ``loaded == ()``.  On macOS 27 or later,
    ``fm serve`` is asked last and listed when it has loaded models.  *http*
    and *timeout* are handled like ``discover``'s: an injected client is used
    for every request and left open; otherwise a new one (with *timeout*,
    ``trust_env=False``) is made and closed.  *macos* — the macOS version
    text (``"27.2"``), ``None`` off macOS, ``"auto"`` =
    ``platform.mac_ver()``; only on macOS 27 or later is ``fm serve`` asked.
    """
    if macos == "auto":
        macos = platform.mac_ver()[0]
    new_macos = _macos_major(macos) >= 27
    candidates = [c for c in _CANDIDATES if not (c[0] == "custom" and not new_macos)]
    own = http is None
    client = http if http is not None else httpx.Client(
        trust_env=False, timeout=timeout,
    )

    try:
        found: list[RunningServer] = []
        for name, label, _port in candidates:
            provider = get_provider(
                name,
                base_url=_FM_SERVE_URL if name == "custom" else None,
                http=client,
            )
            models = provider.loaded_models(timeout=timeout)  # type: ignore[attr-defined]
            if models is not None:
                found.append(RunningServer(
                    name, label, provider.base_url, tuple(models)))
        return found
    finally:
        if own:
            client.close()


def _pick_model(provider: str, models: list[str]) -> str:
    """The model to use: the first loaded one.

    For ``fm serve``, ``system`` when it is listed, else the first.
    """
    if provider == "custom" and "system" in models:
        return "system"
    return models[0]


def _macos_major(version: str | None) -> int:
    """The major part of a macOS version text (``"27.2"`` → 27; 0 for ``None``/``""``)."""
    if not version:
        return 0
    major = version.split(".", 1)[0]
    return int(major) if major.isdigit() else 0


def _message(
    states: list[tuple[str, Provider, list[str] | None]],
    candidates: list[tuple[str, str, int]],
    new_macos: bool,
) -> str:
    """Build the whole ``NoServerFound`` message (one line each)."""
    tried = ", ".join(f"{label} :{port}" for _name, label, port in candidates)
    lines = [f"No LLM server found (tried {tried})."]
    lines.extend(
        _RUNNING_LINES[label]
        for label, _provider, models in states
        if models is not None
    )
    lines.extend(_START_LINES)
    if new_macos:
        lines.append(_APPLE_LINE)
    lines.append(_CHOOSE_LINE)
    return "\n".join(lines)
