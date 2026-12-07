"""LM Studio provider.

Builds on :class:`OpenAiCompatibleProvider` and adds its native
``/api/v0`` endpoints (at the server root — ``base_url`` without a
trailing ``/v1``):

* ``load_model(model)`` — POSTs to
  ``<server root>/api/v0/models/load``.
* ``loaded_models()`` — reads ``GET <server root>/api/v0/models`` and
  returns the ``id`` of every entry that is ``"loaded"`` and an
  ``llm``/``vlm`` (text models in memory; an embedding model does not
  count, and ``/v1/models`` lists every downloaded model and so
  cannot tell).
* ``context_length(model)`` — reads
  ``GET <server root>/api/v0/models`` and finds the entry whose
  ``id`` matches *model*, returning ``loaded_context_length`` or
  ``max_context_length``.
* ``reasoning_toggle(model)`` — reads
  ``GET <server root>/api/v1/models`` and finds the entry whose
  ``key`` matches *model*; ``True`` when
  ``capabilities.reasoning.allowed_options`` holds ``"off"``.
"""

from __future__ import annotations

import httpx

from skim_this.llm.providers.base import Capabilities
from skim_this.llm.providers.openai_compatible import (
    OpenAiCompatibleProvider,
)


class LmStudioProvider(OpenAiCompatibleProvider):
    """Provider for LM Studio's local server.

    Capabilities: has_server, can_list_models, can_load_models,
    reports_context, can_probe.
    """

    name: str = "lmstudio"

    def __init__(
        self,
        base_url: str = "http://localhost:1234/v1",
        *,
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name="lmstudio",
            base_url=base_url,
            capabilities=Capabilities(
                has_server=True,
                needs_api_key=False,
                can_list_models=True,
                can_load_models=True,
                reports_context=True,
                can_probe=True,
            ),
            server_root=server_root,
            api_key=api_key,
            timeout=timeout,
            http=http,
        )
        self._cached_reasoning: dict[str, bool] = {}

    def reasoning_toggle(self, model: str) -> bool:
        """Return ``True`` when *model* can run with reasoning off.

        Reads ``GET <server root>/api/v1/models`` and finds the entry
        whose ``key`` matches *model*; the answer is
        ``capabilities.reasoning.allowed_options`` holding ``"off"``.

        Returns ``False`` for a missing model, a model without that
        entry, an HTTP error or any unexpected body.  The result is
        cached per model: two calls make one request.
        """
        if model in self._cached_reasoning:
            return self._cached_reasoning[model]

        result = False
        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "GET", f"{root}/api/v1/models",
                timeout=5.0, headers=self._build_headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
            models = payload.get("models") if isinstance(payload, dict) else None
            entry = None
            if isinstance(models, list):
                entry = next(
                    (
                        m
                        for m in models
                        if isinstance(m, dict) and m.get("key") == model
                    ),
                    None,
                )
            if entry is not None:
                caps = entry.get("capabilities")
                reasoning = caps.get("reasoning") if isinstance(caps, dict) else None
                options = (
                    reasoning.get("allowed_options")
                    if isinstance(reasoning, dict) else None
                )
                result = isinstance(options, list) and "off" in options
        except Exception:
            result = False

        self._cached_reasoning[model] = result
        return result

    def loaded_models(self, timeout: float = 1.0) -> list[str] | None:
        """Return the text models LM Studio has in memory right now.

        One ``GET <server root>/api/v1/models``; models whose
        ``loaded_instances`` array is non-empty and whose ``type`` is
        ``"llm"`` or ``"vlm"``.  ``None`` when nothing answers
        (refused, timeout, HTTP error, bad JSON or shape); ``[]`` when
        the server runs with nothing loaded.  Never raises, never loads
        a model.
        """
        headers = self._build_headers()
        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "GET", f"{root}/api/v1/models",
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
            entry["key"]
            for entry in models
            if isinstance(entry, dict)
            and isinstance(entry.get("loaded_instances"), list)
            and entry["loaded_instances"]
            and entry.get("type") in ("llm", "vlm")
            and isinstance(entry.get("key"), str)
        ]

    def context_length(self, model: str) -> int | None:
        """Return the context length for *model* via LM Studio's v1 API.

        Reads ``GET <server root>/api/v1/models``, finds the entry whose
        ``key`` matches *model*, and returns the ``context_length`` from
        the first ``loaded_instances`` entry (when positive), else
        ``max_context_length``, else ``None``.

        Returns ``None`` on any failure (HTTP error, missing model,
        bad data).  The result is cached per model: two calls make
        one request.
        """
        if model in self._cached_context:
            return self._cached_context[model]

        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "GET", f"{root}/api/v1/models",
                timeout=5.0, headers=self._build_headers(),
            )
            resp.raise_for_status()
            entry = next(
                (
                    m
                    for m in resp.json().get("models", [])
                    if isinstance(m, dict) and m.get("key") == model
                ),
                None,
            )
        except Exception:
            entry = None

        if entry is None:
            self._cached_context[model] = None  # type: ignore[literal-required]
            return None

        instances = entry.get("loaded_instances")
        if isinstance(instances, list) and instances:
            cfg = instances[0].get("config")
            if isinstance(cfg, dict):
                cl = cfg.get("context_length")
                if isinstance(cl, int) and cl > 0:
                    self._cached_context[model] = cl  # type: ignore[literal-required]
                    return cl

        mcl = entry.get("max_context_length")
        if isinstance(mcl, int) and mcl > 0:
            self._cached_context[model] = mcl  # type: ignore[literal-required]
            return mcl

        self._cached_context[model] = None  # type: ignore[literal-required]
        return None

    def load_model(self, model: str) -> str | None:
        """Explicitly load *model* on LM Studio.

        POSTs ``{"model": model}`` to
        ``<server root>/api/v1/models/load``.

        Returns the reply's ``status`` (default ``"loaded"``) on HTTP
        200 with a ``"status"`` field, and ``None`` for any other status
        or any network error.
        """
        root = self.server_root.rstrip("/")
        headers = self._build_headers()
        try:
            resp = self._request(
                "POST", f"{root}/api/v1/models/load",
                timeout=30.0,
                json={"model": model},
                headers=headers,
            )
            if resp.status_code == 200:
                body = resp.json()
                if isinstance(body, dict) and "error" in body:
                    return None
                return body.get("status", "loaded")
        except Exception:
            pass
        return None
