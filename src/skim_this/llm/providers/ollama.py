"""Ollama provider.

Builds on :class:`OpenAiCompatibleProvider`.  ``list_models()`` first
asks ``<base_url>/models`` (the standard endpoint).  When that returns
nothing, it falls back to the Ollama-native endpoint
``<server root>/api/tags`` (server root = base_url without trailing
``/v1``), with the same 5 s timeout and headers.  Returns ``[]`` when
both fail.  ``loaded_models()`` asks ``<server root>/api/ps`` — the
models Ollama has in memory (never ``/api/tags``, which lists every
downloaded model).  ``context_length()`` asks ``<server root>/api/show``
(the model's ``modelinfo`` carries the context, keyed by architecture).

See the other providers in this package for the constructor arguments.
"""

from __future__ import annotations

import json

import httpx

from skim_this.llm.providers.base import Capabilities
from skim_this.llm.providers.openai_compatible import (
    OpenAiCompatibleProvider,
    _extract_model_names,
)


class OllamaProvider(OpenAiCompatibleProvider):
    """Provider for Ollama's local server (OpenAI-compatible proxy).

    Capabilities: has_server, needs_api_key=False, can_list_models,
    can_probe.
    """

    name: str = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434/v1",
        *,
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name="ollama",
            base_url=base_url,
            capabilities=Capabilities(
                has_server=True,
                needs_api_key=False,
                can_list_models=True,
                can_load_models=False,
                reports_context=False,
                can_probe=True,
            ),
            server_root=server_root,
            api_key=api_key,
            timeout=timeout,
            http=http,
        )

    def list_models(self) -> list[str]:
        """List models via ``/models``, falling back to ``/api/tags``.

        First asks ``<base_url>/models`` (the standard OpenAI-style
        endpoint).  If that returns no recognised models (empty list,
        HTTP error, or bad JSON), falls back to
        ``<server root>/api/tags`` — Ollama's native listing
        endpoint — with the same 5 s timeout and headers.  Returns
        ``[]`` when both fail.
        """
        names = super().list_models()
        if names:
            return names

        # Fallback: the native endpoint lives on the server root.
        try:
            resp = self._request(
                "GET", f"{self.server_root}/api/tags",
                timeout=5.0, headers=self._build_headers(),
            )
            resp.raise_for_status()
            return _extract_model_names(resp.json())
        except (
            httpx.HTTPError,
            json.JSONDecodeError,
            ValueError,
            KeyError,
            TypeError,
        ):
            return []

    def loaded_models(self, timeout: float = 1.0) -> list[str] | None:
        """Return the models Ollama has in memory right now.

        One ``GET <server root>/api/ps`` (never ``/api/tags`` — that
        lists every downloaded model); the ``name`` of every entry,
        in order.  ``None`` when nothing answers (refused, timeout,
        HTTP error, bad JSON or shape); ``[]`` when the server runs
        with nothing in memory.  Never raises, never loads a model.
        """
        headers = self._build_headers()
        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "GET", f"{root}/api/ps",
                timeout=timeout, headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            return None

        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return None
        return [
            item["name"]
            for item in models
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]

    def context_length(self, model: str) -> int | None:
        """Return the context length for *model* via ``/api/show``.

        POSTs ``{"name": model}`` to ``<server root>/api/show`` and reads
        the model's ``modelinfo``: Ollama keys the value by architecture
        (``llama.context_length``, ``qwen2.context_length``, …), so any
        key ending in ``context_length`` is scanned for a positive int
        (the values are strings).  Newer servers also carry
        ``model_parameters.context_length`` — consulted when ``modelinfo``
        has none.  Returns ``None`` on any failure (HTTP error, missing
        model, bad data); the result is cached per model: two calls make
        one request.

        The ``reports_context`` capability stays ``False``: nothing reads
        that flag at runtime and a test table pins it — flip both together
        when that test is touched.
        """
        if model in self._cached_context:
            return self._cached_context[model]
        result: int | None = None
        payload: object = None
        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "POST", f"{root}/api/show",
                json={"name": model},
                timeout=5.0, headers=self._build_headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            info = payload.get("modelinfo")
            if isinstance(info, dict):
                for key, value in info.items():
                    if isinstance(key, str) and key.endswith("context_length"):
                        result = _positive_int(value)
                        if result is not None:
                            break
            if result is None:
                params = payload.get("model_parameters")
                if isinstance(params, dict):
                    result = _positive_int(params.get("context_length"))
        self._cached_context[model] = result
        return result


def _positive_int(value: object) -> int | None:
    """A positive int from an int or a numeric string; else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        try:
            n = int(value.strip())
        except ValueError:
            return None
        return n if n > 0 else None
    return None
