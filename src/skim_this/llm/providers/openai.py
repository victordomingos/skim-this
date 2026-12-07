"""OpenAI provider.

Builds on :class:`OpenAiCompatibleProvider` with the default OpenAI
server URL and capabilities.  No extra behaviour beyond what the
shared class provides.

See the other providers in this package for the constructor arguments.
"""

from __future__ import annotations

import httpx

from skim_this.llm.providers.base import Capabilities
from skim_this.llm.providers.openai_compatible import (
    OpenAiCompatibleProvider,
)


class OpenAiProvider(OpenAiCompatibleProvider):
    """Provider for OpenAI's ``api.openai.com`` server.

    Capabilities: has_server, needs_api_key, can_list_models,
    can_probe=False.
    """

    name: str = "openai"

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        *,
        server_root: str | None = None,
        api_key: str = "no-key",
        timeout: float = 120.0,
        http: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name="openai",
            base_url=base_url,
            capabilities=Capabilities(
                has_server=True,
                needs_api_key=True,
                can_list_models=True,
                can_load_models=False,
                reports_context=False,
                can_probe=False,
            ),
            server_root=server_root,
            api_key=api_key,
            timeout=timeout,
            http=http,
        )
