"""Custom provider.

Same behaviour as :class:`OpenAiCompatibleProvider` but with the
defaults from the table:

* ``base_url`` defaults to ``"http://localhost:1234/v1"``.
* ``api_key`` defaults to ``"no-key"``.
* ``timeout`` defaults to ``120``.
"""

from __future__ import annotations

import httpx

from skim_this.llm.providers.base import Capabilities
from skim_this.llm.providers.openai_compatible import (
    OpenAiCompatibleProvider,
)


class CustomProvider(OpenAiCompatibleProvider):
    """Provider for a user-configured OpenAI-compatible server."""

    name: str = "custom"

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:1234/v1",
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name="custom",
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

