"""MTPLX provider.

Builds on :class:`OpenAiCompatibleProvider`.  ``server_info()`` asks
``<server root>/health`` (5 s) and returns the same dict as
``OpenAiCompatibleLlm.mtplx_info`` had, with keys:

* ``loaded`` — ``model.name``, or ``"unknown"`` when missing.
* ``generation_mode``, ``mtp_enabled``, ``depth``, ``load_mtp``,
  ``api_key_required``, ``stream_interval``, ``warmup``,
  ``reasoning_parser``.

Returns ``None`` when the reply has no ``model`` or on any failure.
``loaded_models()`` asks the same ``/health`` endpoint and returns
``[model.name]``, or ``[]`` when the reply has no model.

See the other providers in this package for the constructor arguments.
"""

from __future__ import annotations

import httpx
from typing import TYPE_CHECKING, Any

from skim_this.llm.providers.base import Capabilities
from skim_this.llm.providers.openai_compatible import (
    OpenAiCompatibleProvider,
)

if TYPE_CHECKING:
    from skim_this.llm.base import Llm


class MtplxProvider(OpenAiCompatibleProvider):
    """Provider for the MTPLX inference server.

    Capabilities: has_server, needs_api_key=False, can_list_models,
    can_probe.
    """

    name: str = "mtplx"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000/v1",
        *,
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name="mtplx",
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

    def server_info(self) -> dict[str, Any] | None:
        """Return MTPLX health info from ``/health``.

        Queries ``GET <server root>/health`` (5 s timeout).  When the
        response contains a top-level ``model`` key, builds a dict
        with:

        * ``loaded`` — ``model.name``, or ``"unknown"`` when missing.
        * ``generation_mode``, ``mtp_enabled``, ``depth``,
          ``load_mtp``, ``api_key_required``, ``stream_interval``,
          ``warmup``, ``reasoning_parser``.

        Returns ``None`` when the reply has no ``model``, or on any
        failure (HTTP error, refused, non-object JSON).  Uses the
        injected ``http`` client when present; otherwise creates a
        short-lived client and closes it.
        """
        try:
            injected = self._http is not None
            client = self._http if injected else httpx.Client(
                base_url=self.server_root, timeout=5.0,
            )
            try:
                resp = client.get(f"{self.server_root.rstrip('/')}/health")
                resp.raise_for_status()
                data = resp.json()
            except Exception:
                return None
            finally:
                if not injected:
                    client.close()

            model_info = data.get("model")
            if not model_info:
                return None

            return {
                "loaded": model_info.get("name", "unknown"),
                "generation_mode": data.get("generation_mode"),
                "load_mtp": data.get("load_mtp"),
                "mtp_enabled": data.get("mtp_enabled"),
                "depth": data.get("depth"),
                "api_key_required": data.get("api_key_required"),
                "stream_interval": data.get("stream_interval"),
                "warmup": data.get("warmup"),
                "reasoning_parser": data.get("reasoning_parser"),
            }
        except Exception:
            return None

    def loaded_models(self, timeout: float = 1.0) -> list[str] | None:
        """Return MTPLX's loaded model, if any.

        One ``GET <server root>/health``; ``[model.name]`` when the
        reply carries a model, ``[]`` when it does not (for example
        while it is still starting).  ``None`` when nothing answers
        (refused, timeout, HTTP error, bad JSON or shape).  Never
        raises, never loads a model.
        """
        headers = self._build_headers()
        try:
            root = self.server_root.rstrip("/")
            resp = self._request(
                "GET", f"{root}/health",
                timeout=timeout, headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            return None

        if not isinstance(payload, dict):
            return None
        model = payload.get("model")
        name = model.get("name") if isinstance(model, dict) else None
        if isinstance(name, str) and name:
            return [name]
        return []
