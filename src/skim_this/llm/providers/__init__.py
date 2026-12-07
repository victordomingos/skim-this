"""Provider registry.

Exports
-------
* ``available_providers()`` — list of known providers.
* ``get_provider(name, …)`` — look up (or create) a provider by name.

The registry builds every provider from the classes in this package:
LM Studio, custom and MLX keep their own classes; Ollama, MTPLX and
OpenAI each have their own class (``OllamaProvider``,
``MtplxProvider``, ``OpenAiProvider``) that builds on the shared
:class:`OpenAiCompatibleProvider`.
"""

from __future__ import annotations

import httpx

from skim_this.llm.base import LlmError
from skim_this.llm.providers.base import Capabilities, Provider
from skim_this.llm.providers.custom import CustomProvider
from skim_this.llm.providers.lmstudio import LmStudioProvider
from skim_this.llm.providers.mlx import MlxProvider
from skim_this.llm.providers.ollama import OllamaProvider
from skim_this.llm.providers.openai import OpenAiProvider
from skim_this.llm.providers.mtplx import MtplxProvider

__all__ = [
    "available_providers",
    "get_provider",
    "Provider",
    "Capabilities",
]

# Ordered list of known providers (the order in the specification table).
_KNOWN: list[str] = [
    "lmstudio",
    "ollama",
    "mtplx",
    "openai",
    "custom",
    "mlx",
]


def available_providers() -> list[str]:
    """Return the names of all known providers in definition order."""
    return list(_KNOWN)


def get_provider(
    name: str,
    *,
    base_url: str | None = None,
    api_key: str = "no-key",
    timeout: float = 120.0,
    http: httpx.Client | None = None,
) -> Provider:
    """Look up (or create) a provider by (case-insensitive) name.

    *base_url*, *api_key*, *timeout* and *http* override the provider's
    defaults.  An unknown name raises ``LlmError`` listing the known
    providers.  Building a provider never touches the network.
    """
    key = name.lower()

    if key == "mlx":
        return MlxProvider()  # no server: ignores the parameters

    if key == "lmstudio":
        return LmStudioProvider(
            base_url or "http://localhost:1234/v1",
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    if key == "custom":
        return CustomProvider(
            base_url=base_url or "http://localhost:1234/v1",
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    if key == "ollama":
        return OllamaProvider(
            base_url=base_url or "http://localhost:11434/v1",
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    if key == "mtplx":
        return MtplxProvider(
            base_url=base_url or "http://127.0.0.1:8000/v1",
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    if key == "openai":
        return OpenAiProvider(
            base_url=base_url or "https://api.openai.com/v1",
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    available = available_providers()
    raise LlmError(
        f"Unknown provider '{name}'. Available: {', '.join(available)}"
    )
