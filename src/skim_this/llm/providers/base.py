"""Provider contract: capabilities and abstract base class.

A **provider** is a server or engine with no model chosen yet.
``open(model)`` returns the session (an ``Llm``).
"""

from __future__ import annotations

import dataclasses
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from skim_this.llm.base import Llm

from skim_this.llm.base import NotSupportedError


@dataclasses.dataclass(frozen=True)
class Capabilities:
    """Feature flags for a provider.

    Order matters — these correspond to the six booleans in the
    table that defines every known provider.
    """

    has_server: bool
    needs_api_key: bool
    can_list_models: bool
    can_load_models: bool
    reports_context: bool
    can_probe: bool


class Provider(ABC):
    """Abstract base for a provider (no model chosen yet).

    Attributes
    ----------
    name : str
        Canonical provider name (lowercase).
    capabilities : Capabilities
        Feature flags for this provider.
    base_url : str | None
        Default server URL, or ``None`` when there is no server.
    """

    name: str
    capabilities: Capabilities
    base_url: str | None

    # ── Abstract methods (must be implemented) ─────────────────

    @abstractmethod
    def is_available(self) -> bool:
        """Return ``True`` when the provider is reachable."""

    @abstractmethod
    def open(self, model: str) -> "Llm":
        """Open a session for *model*.  Sends no request."""

    # ── Default implementations (override as needed) ───────────

    def list_models(self) -> list[str]:
        """List available models.  Default: raises."""
        raise NotSupportedError(
            "This provider does not support listing models"
        )

    def load_model(self, model: str) -> str | None:
        """Explicitly load a model.  Default: raises."""
        raise NotSupportedError(
            "This provider does not support model loading"
        )

    def context_length(self, model: str) -> int | None:
        """Return the context length for *model*, or ``None``."""
        return None

    def server_info(self) -> dict | None:
        """Return server metadata (loaded model, MTP, auth).  Default: ``None``."""
        return None

    def reasoning_toggle(self, model: str) -> bool:
        """Return ``True`` when *model* can run with reasoning turned off.

        Default: ``False``, with no request (providers that do not
        report the capability — e.g. OpenAI-compatible servers in
        general, MLX).
        """
        return False

