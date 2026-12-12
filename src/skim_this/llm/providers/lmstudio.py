"""LM Studio provider.

Builds on :class:`OpenAiCompatibleProvider` and adds its native
``/api/v0`` endpoints (at the server root — ``base_url`` without a
trailing ``/v1``):

* ``load_model(model)`` — POSTs to
  ``<server root>/api/v0/models/load``.
* ``loaded_models()`` — reads both ``GET <server root>/api/v0/models``
  (every entry whose ``state`` is ``"loaded"``) and
  ``GET <server root>/api/v1/models`` (every entry whose
  ``loaded_instances`` is non-empty) and returns the union of their
  ids; an embedding model does not count.  The union is deliberate
  (user, 2026-12-10): v1's ``loaded_instances`` stays empty for models
  loaded outside its load endpoint (the LM Studio UI, a client's
  auto-load) while v0 reports every loaded instance — and a server
  without ``/api/v0`` (an older LM Studio) falls back to v1 alone.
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

import time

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

        The union of two reads: ``GET <server root>/api/v0/models`` —
        every entry whose ``state`` is ``"loaded"`` — and
        ``GET <server root>/api/v1/models`` — every entry whose
        ``loaded_instances`` array is non-empty.  v0 goes first (the id
        it reports is what a request should name); a v1 addition keeps
        an older server, without ``/api/v0``, working.  An embedding
        model does not count in either.

        The union is deliberate (user, 2026-12-10): v1's
        ``loaded_instances`` stays empty for a model loaded in the LM
        Studio UI or by a client's auto-load, while v0 reports every
        loaded instance — auto mode saw nothing in memory and tried to
        load a different quantisation than the one the user had loaded.

        An endpoint that cannot be read is skipped; ``None`` only when
        neither answers (refused, timeout, HTTP error, bad JSON or
        shape); ``[]`` when the server runs with nothing loaded.  Never
        raises, never loads a model.
        """
        headers = self._build_headers()
        root = self.server_root.rstrip("/")
        loaded: list[str] = []
        answered = False

        try:
            resp = self._request(
                "GET", f"{root}/api/v0/models",
                timeout=timeout, headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            answered = True
            for item in payload["data"]:
                if (
                    isinstance(item, dict)
                    and item.get("state") == "loaded"
                    and item.get("type") in ("llm", "vlm")
                    and isinstance(item.get("id"), str)
                    and item["id"] not in loaded
                ):
                    loaded.append(item["id"])

        try:
            resp = self._request(
                "GET", f"{root}/api/v1/models",
                timeout=timeout, headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("models"), list):
            answered = True
            for entry in payload["models"]:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("loaded_instances"), list)
                    and entry["loaded_instances"]
                    and entry.get("type") in ("llm", "vlm")
                    and isinstance(entry.get("key"), str)
                    and entry["key"] not in loaded
                ):
                    loaded.append(entry["key"])

        return loaded if answered else None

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

        A refusal is not fatal on its own: the server's load guardrails
        refuse intermittently (engine config, RAM guardrail while another
        instance is being evicted), and a moment's patience clears them —
        so a refused load is retried (with a short backoff) before the
        refusal is reported, and after every refusal the loaded set is read
        once more: when the model shows up there anyway, the refusal is
        swallowed and the model is reported loaded (user, 2026-12-07).
        """
        root = self.server_root.rstrip("/")
        headers = self._build_headers()
        delay = 0.5
        for attempt in range(3):
            refused = False
            try:
                resp = self._request(
                    "POST", f"{root}/api/v1/models/load",
                    timeout=30.0,
                    json={"model": model},
                    headers=headers,
                )
                body = None
                try:
                    body = resp.json()
                except Exception:
                    body = None
                if isinstance(body, dict) and "error" in body:
                    # The server refused (guardrail, engine config): the
                    # model may be in memory anyway.
                    refused = True
                    if self._loaded_after_refusal(model) is not None:
                        return "loaded"
                elif resp.status_code == 200 and isinstance(body, dict):
                    return body.get("status", "loaded")
            except Exception:
                pass
            if not refused:
                break
            if attempt < 2:
                time.sleep(delay)
                delay *= 2
        return None

    def _loaded_after_refusal(self, model: str) -> str | None:
        """``"loaded"`` when a refused load left *model* in memory anyway.

        The server's load guardrails refuse a load for reasons that do not
        mean the model is absent (another instance already holds it, or a
        RAM guardrail while one is being evicted).  One more read of the
        loaded set settles it; ``None`` keeps the refusal visible.
        """
        time.sleep(0.5)
        loaded = self.loaded_models(timeout=2.0)
        if loaded is not None and model in loaded:
            return "loaded"
        return None
