"""Local MLX provider — runs the model in-process (Apple Silicon only).

Uses ``mlx-lm`` to load and generate text inside the same process.
No external server is required.

When the package is not installed, importing this module (or
instantiating ``MlxLlm``) raises ``LlmError`` with the install hint.
"""

from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable

from skim_this.llm.base import Llm, LlmConfig, LlmError, LlmUsage, Cancelled
from skim_this.llm.repetition import RepetitionGuard, trim_repetition

if TYPE_CHECKING:
    from mlx.nn.layers.base import Module  # type: ignore[import-untyped]
    from mlx_lm.tokenizer_utils import TokenizerWrapper  # type: ignore[import-untyped]


class _ThinkFilter:
    """Stateful filter that hides a leading ``<think>…</think>`` block.

    A block only exists if the stream, ignoring leading whitespace,
    *starts* with ``<think>``; a ``<think>`` appearing later in the text
    is normal output.  ``feed`` returns the part of each piece that
    may be shown (possibly ``""``); ``flush`` returns whatever was
    still held back once the stream ends.
    """

    _START = "<think>"
    _END = "</think>"

    _PREFIX = 0    # deciding whether the stream starts with <think>
    _IN_BLOCK = 1  # inside a <think>…</think> block
    _DONE = 2      # past the block: pass pieces through unchanged

    def __init__(self) -> None:
        self._phase = self._PREFIX
        self._held = ""

    def feed(self, piece: str) -> str:
        if self._phase == self._DONE:
            return piece
        self._held += piece
        if self._phase == self._PREFIX:
            stripped = self._held.lstrip()
            if stripped.startswith(self._START):
                # A real block starts here: hide until </think>.
                self._phase = self._IN_BLOCK
                self._held = stripped[len(self._START):]
            elif self._START.startswith(stripped):
                # Still could grow into <think>: keep holding.
                return ""
            else:
                # Definitely not a block: release what we held.
                self._phase = self._DONE
                held = self._held
                self._held = ""
                return held
        end = self._held.find(self._END)
        if end < 0:
            # _END not complete yet (may span pieces): keep holding.
            return ""
        after = self._held[end + len(self._END):]
        self._phase = self._DONE
        self._held = ""
        return after.lstrip()

    def flush(self) -> str:
        if self._phase == self._IN_BLOCK:
            # The block never closed: its contents stay hidden.
            self._held = ""
            return ""
        self._phase = self._DONE
        held = self._held
        self._held = ""
        return held


class MlxLlm:
    """In-process LLM backed by ``mlx-lm`` (Apple Silicon only).

    The model is loaded in ``__init__`` (blocking) inside a
    ``ThreadPoolExecutor(max_workers=1)`` so that both loading and
    all subsequent generation calls share a single MLX thread.

    Uses **lazy import**: ``import mlx_lm`` happens only when an
    instance is created.  Without the package:
    ``LlmError("The mlx provider needs mlx-lm: pip install 'skim-this[mlx]' (Apple Silicon only)"``).

    Attributes
    ----------
    _config : LlmConfig
        Best-effort config (used by ``--debug`` and timing footer).
    """

    def __init__(self, model: str, *, max_tokens: int = 4096) -> None:  # noqa: PLR0913
        self._model_name: str = model
        self._max_tokens = max_tokens
        try:
            import mlx_lm  # noqa: F401
        except ImportError:
            raise LlmError(
                "The mlx provider needs mlx-lm: pip install 'skim-this[mlx]' (Apple Silicon only)"
            ) from None

        self._executor = ThreadPoolExecutor(max_workers=1)

        self._config = LlmConfig(
            provider="mlx",
            model=model,
            base_url="",
            api_key="no-key",
            max_tokens=max_tokens,
        )

        self._load_future = self._executor.submit(
            self._load_model, model,
        )
        try:
            self._model, self._tokenizer = self._load_future.result()
        except Exception as exc:
            raise LlmError(
            f"Model '{model}' failed to load: {exc}"
            ) from exc

    def _load_model(self, model: str):  # type: ignore[no-untyped-def]
        import mlx_lm
        model_obj, tokenizer = mlx_lm.load(model)
        return model_obj, tokenizer  # type: ignore[return-value]

    def complete(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        text, _ = self._generate(system, prompt, on_token=on_token, request_start_time=0.0)
        return text

    def complete_with_usage(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
        request_start_time: float = 0.0,
        max_tokens: int | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[str, LlmUsage]:
        # *cancel* is accepted for signature parity with the HTTP client
        # but not honoured here: generation is in-process, and the
        # cooperative check still happens on every content token via the
        # wrapped callback (the caller passes it through ``on_token``).
        text, usage = self._generate(system, prompt, on_token=on_token, request_start_time=request_start_time,
                                     max_tokens=max_tokens)
        return text, usage

    # ── Chat (message-list) API ──────────────────────────────────────

    def complete_chat(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        """Send a chat request with an explicit message list."""
        text, _ = self._generate_chat(messages, on_token=on_token, request_start_time=0.0)
        return text

    def _complete_chat_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None = None,
        request_start_time: float = 0.0,
        max_tokens: int | None = None,
    ) -> tuple[str, LlmUsage]:
        """Send a chat request with an explicit message list and return (text, usage)."""
        text, usage = self._generate_chat(messages, on_token=on_token, request_start_time=request_start_time,
                                          max_tokens=max_tokens)
        return text, usage

    def _build_chat_messages(self, messages: list[dict[str, str]]) -> str:
        """Apply the chat template to an explicit message list."""
        try:
            return self._tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=False,
                enable_thinking=False,
            )
        except TypeError:
            return self._tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=False,
            )

    def _generate_chat(
        self,
        messages: list[dict[str, str]],
        *,
        on_token: Callable[[str], None] | None,
        request_start_time: float,
        max_tokens: int | None = None,
    ) -> tuple[str, LlmUsage]:
        """Generate text from an explicit message list (chat mode).

        The prompt is built from the full message list via
        ``apply_chat_template``, then generated the same way as
        ``_generate``.
        """
        import mlx_lm

        limit = max_tokens if max_tokens is not None else self._max_tokens
        prompt_str = self._build_chat_messages(messages)
        token_q: queue.Queue[Any] = queue.Queue()
        last_resp_holder: list[Any] = []
        _stop = threading.Event()

        def _generate_task() -> None:
            try:
                for resp in mlx_lm.stream_generate(
                    self._model,
                    self._tokenizer,
                    prompt_str,
                    max_tokens=limit,
                ):
                    if _stop.is_set():
                        break
                    text = resp.text if hasattr(resp, "text") else ""
                    last_resp_holder.append(resp)
                    token_q.put(text)
                token_q.put(None)
            except Exception as exc:
                token_q.put(exc)
                token_q.put(None)

        future = self._executor.submit(_generate_task)

        final_parts: list[str] = []
        usage = LlmUsage()
        filt = _ThinkFilter()
        ttft = 0.0
        use_start = (
            request_start_time
            if request_start_time > 0.0
            else time.monotonic()
        )

        def _emit(part: str) -> None:
            nonlocal ttft
            if not part:
                return
            final_parts.append(part)
            if ttft == 0.0:
                ttft = time.monotonic() - use_start
            if on_token is not None:
                on_token(part)

        guard = RepetitionGuard()
        repeating = False

        try:
            while True:
                item = token_q.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise LlmError(str(item)) from item
                visible = filt.feed(item)
                _emit(visible)
                if visible and guard.feed(visible):
                    repeating = True
                    _stop.set()
                    break
            if not repeating:
                _emit(filt.flush())
        except BaseException as exc:  # noqa: BLE001
            _stop.set()
            future.result()
            raise

        usage.ttft = ttft

        if last_resp_holder:
            lr = last_resp_holder[-1]
            if hasattr(lr, "prompt_tokens"):
                usage.prompt_tokens = lr.prompt_tokens
            if hasattr(lr, "generation_tokens"):
                usage.completion_tokens = lr.generation_tokens
            usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
            if getattr(lr, "finish_reason", None) == "length":
                usage.truncated = True

        future.result()

        text = "".join(final_parts)
        if repeating:
            text = trim_repetition(text)[0]
            usage.repeating = True

        return text, usage
    def context_length(self) -> int | None:
        """Return ``None`` — the user sets ``--max-chars`` explicitly.

        To implement this one would need to read the model's
        ``config.json`` (field ``max_position_embeddings``) from the
        local path or Hugging Face repo.  Omitted for now: the user
        controls the budget via ``--max-chars``.
        """
        return None

    def _build_prompt(self, system: str, prompt: str) -> str:
        try:
            return self._tokenizer.apply_chat_template(
                [{"role": "system", "content": system},
                 {"role": "user", "content": prompt}],
                add_generation_prompt=True,
                tokenize=False,
                enable_thinking=False,
            )
        except TypeError:
            return self._tokenizer.apply_chat_template(
                [{"role": "system", "content": system},
                 {"role": "user", "content": prompt}],
                add_generation_prompt=True,
                tokenize=False,
            )

    def _generate(
        self,
        system: str,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None,
        request_start_time: float,
        max_tokens: int | None = None,
    ) -> tuple[str, LlmUsage]:
        import mlx_lm

        # The reply limit: this request's override, else the one the
        # session was created with.
        limit = max_tokens if max_tokens is not None else self._max_tokens

        prompt_str = self._build_prompt(system, prompt)
        token_q: queue.Queue[Any] = queue.Queue()
        last_resp_holder: list[Any] = []
        _stop = threading.Event()

        def _generate_task() -> None:
            try:
                for resp in mlx_lm.stream_generate(
                    self._model,
                    self._tokenizer,
                    prompt_str,
                    max_tokens=limit,
                ):
                    if _stop.is_set():
                        break
                    text = resp.text if hasattr(resp, "text") else ""
                    last_resp_holder.append(resp)
                    token_q.put(text)
                token_q.put(None)
            except Exception as exc:
                token_q.put(exc)
                token_q.put(None)

        future = self._executor.submit(_generate_task)

        final_parts: list[str] = []
        usage = LlmUsage()
        filt = _ThinkFilter()
        ttft = 0.0
        use_start = (
            request_start_time
            if request_start_time > 0.0
            else time.monotonic()
        )

        def _emit(part: str) -> None:
            nonlocal ttft
            if not part:
                return
            final_parts.append(part)
            if ttft == 0.0:
                ttft = time.monotonic() - use_start
            if on_token is not None:
                on_token(part)

        guard = RepetitionGuard()
        repeating = False

        # One loop for both modes: read the queue while the task runs,
        # filter a leading reasoning block, and emit each visible part
        # (to on_token, when there is one).  The repetition guard
        # stops the run as soon as the reply loops: the engine is told
        # to stop and the final flush is skipped.
        try:
            while True:
                item = token_q.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise LlmError(str(item)) from item
                visible = filt.feed(item)
                _emit(visible)
                if visible and guard.feed(visible):
                    repeating = True
                    _stop.set()
                    break
            if not repeating:
                _emit(filt.flush())
        except BaseException as exc:  # noqa: BLE001
            _stop.set()
            future.result()  # ignore any exception from the task
            raise

        usage.ttft = ttft

        if last_resp_holder:
            lr = last_resp_holder[-1]
            if hasattr(lr, "prompt_tokens"):
                usage.prompt_tokens = lr.prompt_tokens
            if hasattr(lr, "generation_tokens"):
                usage.completion_tokens = lr.generation_tokens
            usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
            if getattr(lr, "finish_reason", None) == "length":
                usage.truncated = True

        future.result()  # re-raise any exception from the task

        text = "".join(final_parts)
        if repeating:
            text = trim_repetition(text)[0]
            usage.repeating = True

        return text, usage
