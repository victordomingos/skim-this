"""MLX provider (Apple Silicon in-process).

No server.  ``is_available()`` is ``True`` when the ``mlx_lm``
package is installed — checked with ``importlib.util.find_spec``,
which inspects the path without importing the package (importing it
loads Metal and takes seconds).
``open(model)`` returns ``MlxLlm(model)``.
"""

from __future__ import annotations

import importlib.util
from typing import TYPE_CHECKING

from skim_this.llm.providers.base import Capabilities, Provider

if TYPE_CHECKING:
    from skim_this.llm.base import Llm


def _mlx_lm_installed() -> bool:
    """Return ``True`` when the ``mlx_lm`` package exists, without importing it."""
    try:
        return importlib.util.find_spec("mlx_lm") is not None
    except (ImportError, AttributeError, ValueError):
        return False


class MlxProvider(Provider):
    """Provider for MLX (Apple Silicon in-process).

    All capabilities are ``False`` (no server operations).
    """

    name: str = "mlx"
    capabilities: Capabilities = Capabilities(
        has_server=False,
        needs_api_key=False,
        can_list_models=False,
        can_load_models=False,
        reports_context=False,
        can_probe=False,
    )
    base_url: str | None = None

    def __init__(self) -> None:
        pass  # no state needed

    def is_available(self) -> bool:
        """Return ``True`` when the ``mlx_lm`` package is installed."""
        return _mlx_lm_installed()

    def open(
        self,
        model: str,
        *,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> Llm:
        """Return a ``MlxLlm`` session for *model*.

        *max_tokens* goes to the session (the reply limit).  MLX
        already builds its prompt with thinking off, so
        *reasoning_effort* is accepted and not used.
        """
        from skim_this.llm.mlx_local import MlxLlm

        return MlxLlm(model, max_tokens=max_tokens)  # type: ignore[no-any-return]
