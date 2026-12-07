"""``LazyLlm``: a session built in a background thread.

The CLI's ``_LazyLlm`` becomes a library class.  It receives the
build as a zero-argument function (dependency injection), so it
knows nothing about providers or the CLI.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from skim_this.llm.base import LlmConfig, LlmUsage


class LazyLlm:
    """Builds the real LLM in a background thread.

    The *build* function is resolved at call time, so this class knows
    nothing about providers or how sessions are created.  If the build
    fails (e.g. no model loaded), the stored error is raised at first
    use.  ``_config`` is the *config* argument until the build finishes,
    then reflects the resolved session's own config.
    """

    def __init__(
        self,
        build: Callable[[], object],
        *,
        config: LlmConfig | None = None,
    ) -> None:
        self._build: Callable[[], object] = build
        self._config_val: LlmConfig | None = config
        self._llm: object | None = None
        self._error: BaseException | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._build_session, name="skim-this-llm", daemon=True,
        )
        self._thread.start()

    def _build_session(self) -> None:
        try:
            self._llm = self._build()
        except BaseException as exc:  # surfaced at first use
            self._error = exc
        finally:
            self._ready.set()

    @property
    def ready(self) -> bool:
        """True once the background build has finished (success or failure)."""
        return self._ready.is_set()

    @property
    def error(self) -> BaseException | None:
        """The exception raised during background build, or ``None``."""
        return self._error

    def wait(self, timeout: float | None = None) -> bool:
        """Wait up to *timeout* seconds; return ``ready``."""
        self._ready.wait(timeout)
        return self._ready.is_set()

    def resolve(self) -> object:
        """Block until the build finishes; raise the stored error on failure."""
        self._ready.wait()
        if self._error is not None:
            raise self._error
        assert self._llm is not None
        return self._llm

    # ── Llm protocol (delegates after resolve) ──────────────────────

    def complete(self, system: str, prompt: str, **kwargs: Any) -> str:
        return self.resolve().complete(system, prompt, **kwargs)  # type: ignore[union-attr]

    def complete_with_usage(
        self, system: str, prompt: str, **kwargs: Any,
    ) -> tuple[str, LlmUsage]:
        real = self.resolve()
        fn = getattr(real, "complete_with_usage", None)
        if callable(fn):
            return fn(system, prompt, **kwargs)  # type: ignore[no-any-return]
        return (  # type: ignore[union-attr]
            real.complete(system, prompt, **kwargs),
            LlmUsage(),
        )

    def complete_chat(
        self,
        messages: "list[dict[str, str]]",
        *,
        on_token: "Callable[[str], None] | None" = None,
    ) -> "str":
        """Chat-completions request with an explicit message list.

        The free-form chat (New Chat) goes through here: the underlying
        session (openai_http, mlx_local) implements ``complete_chat``;
        a session that does not falls back to a single-turn
        ``complete_with_usage`` so the conversation still answers.
        """
        real = self.resolve()
        fn = getattr(real, "complete_chat", None)
        if callable(fn):
            return fn(messages, on_token=on_token)  # type: ignore[no-any-return]
        system = "\n".join(
            m.get("content", "") for m in messages if m.get("role") == "system"
        )
        prompt = "\n".join(
            m.get("content", "") for m in messages if m.get("role") != "system"
        )
        return self.complete_with_usage(system, prompt)[0]

    # ── Introspection ───────────────────────────────────────────────

    @property
    def _config(self) -> LlmConfig | None:
        """The real config once built; a best-effort one before that."""
        if self._llm is not None:
            return getattr(self._llm, "_config", None)
        return self._config_val

    def context_length(self) -> int | None:
        """Delegate to the real LLM if it has ``context_length``."""
        real = getattr(self.resolve(), "context_length", None)
        if callable(real):
            return real()  # type: ignore[no-any-return]
        return None

    def close(self) -> None:
        """Close the underlying LLM, if it supports it."""
        real = getattr(self._llm, "close", None)
        if callable(real):
            real()
