"""Shared OpenAI-compatible provider class.

One class serves every OpenAI-compatible server.  It is built from a
name, a default URL and capabilities; the keyword arguments override
the defaults:

* ``base_url`` — the server URL, exactly as given (a trailing slash
  is harmless).
* ``api_key`` — default ``"no-key"`` (no ``Authorization`` header).
* ``timeout`` — the LLM request timeout in seconds (default ``120``);
  it goes into the session's ``LlmConfig`` and is *not* the budget
  for the provider's own quick calls.
* ``http`` — an optional ``httpx.Client`` owned by the caller.

Model listing, the availability check and the loaded-models probe ask
``<base_url>/models``, with ``base_url`` exactly as given minus any
trailing slash.  The server root (``base_url`` without a trailing
``/v1``) is only for a provider's native endpoints, such as Ollama's
``/api/tags``.

When ``http`` is given, every request the provider makes goes
through it; the caller owns the client, so the provider never closes
it.  The per-request timeout is applied on every request, including
through an injected client, which would otherwise wait its own (and
possibly much longer) default.  Without an injected client, each
request builds a short-lived client and closes it when the request
is done: 5 s for the quick calls (availability, model listing,
context length, loaded models) and 30 s for an explicit model load.

Requests send ``Authorization: Bearer <key>`` unless the key is
``"no-key"``.
"""

from __future__ import annotations

import httpx
from typing import TYPE_CHECKING, Any

from skim_this.llm.base import LlmConfig
from skim_this.llm.openai_http import OpenAiCompatibleLlm
from skim_this.llm.providers.base import Capabilities, Provider

if TYPE_CHECKING:
    from skim_this.llm.base import Llm


def _extract_model_names(payload: Any) -> list[str]:
    """Return recognised model names from an API response payload.

    Recognised shapes:
    - ``{"data": [{"id": "..."}, ...]}``  →  the ``id`` values;
    - ``{"models": [{"name": "..."}, ...]}``  →  the ``name`` values;
    - anything else (or missing the expected sub-key)  →  ``[]``.

    This is called on every successful (200) response so the caller
    can distinguish “empty / unknown format” from “has models” and
    decide whether to try the next endpoint.
    """
    if not isinstance(payload, dict):
        return []

    # OpenAI-style: ``data`` → list of dicts with ``id``.
    data = payload.get("data")
    if isinstance(data, list):
        return [
            item["id"]
            for item in data
            if isinstance(item, dict) and "id" in item
        ]

    # Ollama-style (and some proxies): ``models`` → list of dicts with ``name``.
    models = payload.get("models")
    if isinstance(models, list):
        return [
            item["name"]
            for item in models
            if isinstance(item, dict) and "name" in item
        ]

    return []


class OpenAiCompatibleProvider(Provider):
    """Provider for any OpenAI-compatible /chat/completions server.

    Attributes
    ----------
    name : str
        Canonical provider name.
    capabilities : Capabilities
        Feature flags for this provider.
    base_url : str
        Server URL, exactly as given.
    server_root : str
        ``base_url`` without a trailing ``/v1`` — the home of a
        provider's native endpoints.
    api_key : str
        API key (default ``"no-key"`` — no header sent).
    timeout : float
        LLM request timeout in seconds (default 120).
    """

    name: str
    capabilities: Capabilities
    base_url: str
    api_key: str
    timeout: float

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        capabilities: Capabilities | None = None,
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        self.name = name
        self.capabilities = capabilities or Capabilities(
            has_server=False,
            needs_api_key=False,
            can_list_models=False,
            can_load_models=False,
            reports_context=False,
            can_probe=False,
        )
        self.base_url = base_url
        if server_root is not None:
            self.server_root: str = server_root
        else:
            root = base_url.rstrip("/")
            self.server_root = root[: -len("/v1")] if root.endswith("/v1") else root
        # The models endpoint is ``base_url`` itself, minus any trailing
        # slash, with ``/models`` appended — whatever the path is.
        self._models_url = base_url.rstrip("/") + "/models"
        self.api_key = api_key
        self.timeout = timeout
        self._http = http
        self._cached_context: dict[str, int | None] = {}

    # ── HTTP plumbing ──────────────────────────────────────────────

    def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send one request to the absolute *url*.

        Uses the caller's client when one was injected (it is owned
        by the caller and never closed).  Otherwise a short-lived
        client with *timeout* is created for the request and closed
        when it finishes.  *timeout* is passed with every request in
        either case, so it also overrides an injected client's
        default (a 1 s probe must not wait a 120 s default).
        """
        injected = self._http is not None
        client = self._http if injected else httpx.Client(timeout=timeout)
        try:
            return client.request(method, url, timeout=timeout, **kwargs)
        finally:
            if not injected:
                client.close()

    def _build_headers(self) -> dict[str, str] | None:
        """Build headers dict when an API key is required."""
        if self.api_key and self.api_key != "no-key":
            return {"Authorization": f"Bearer {self.api_key}"}
        return None

    # ── Provider operations ────────────────────────────────────────

    def is_available(self) -> bool:
        """Return ``True`` when ``GET <base_url>/models`` answers 2xx."""
        try:
            resp = self._request(
                "GET", self._models_url,
                timeout=5.0, headers=self._build_headers(),
            )
            resp.raise_for_status()
            return True
        except Exception:
            return False

    def list_models(self) -> list[str]:
        """List available models via ``<base_url>/models``.

        Returns ``[]`` when the server is unreachable — never raises.
        """
        headers = self._build_headers()
        try:
            resp = self._request(
                "GET", self._models_url,
                timeout=5.0, headers=headers,
            )
            resp.raise_for_status()
            payload: object | None = resp.json()
        except (httpx.HTTPError, ValueError):
            payload = None  # refused / HTTP error / bad JSON

        if payload is not None:
            return _extract_model_names(payload)
        return []

    def loaded_models(self, timeout: float = 1.0) -> list[str] | None:
        """Return the model ids this server is serving right now.

        One ``GET <base_url>/models``; the ``id`` of every entry of
        the OpenAI-style ``data`` list, in order.  ``None`` when
        nothing answers (refused, timeout, HTTP error, bad JSON or an
        unrecognised shape); ``[]`` when the server answers but lists
        no model.  Never raises, never loads a model.
        """
        headers = self._build_headers()
        try:
            resp = self._request(
                "GET", self._models_url,
                timeout=timeout, headers=headers,
            )
            resp.raise_for_status()
            payload: object = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return None
        return [
            item["id"]
            for item in data
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]

    def open(
        self,
        model: str,
        *,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> Llm:
        """Return an ``OpenAiCompatibleLlm`` session for *model*.

        Sends no request — the session keeps a reference to the
        provider it was opened through, so its ``context_length()``
        asks the provider.  *max_tokens* (the reply limit) and
        *reasoning_effort* (sent as is, e.g. ``"none"``) go into the
        session's ``LlmConfig``.
        """
        session = OpenAiCompatibleLlm(
            LlmConfig(
                provider=self.name,
                model=model,
                base_url=self.base_url,
                api_key=self.api_key,
                timeout=int(self.timeout),
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            ),
        )
        session._provider = self  # type: ignore[attr-defined]
        return session
