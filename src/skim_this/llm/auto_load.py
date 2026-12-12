"""Making sure a model is actually in memory before the first request.

LM Studio's v0 load endpoint (``POST /api/v0/models/load``) returns as
soon as the load is *accepted* — the load itself runs in the background.
Firing it and moving on (the old behaviour) meant the first chat
request hit an empty server and died with ``HTTP 400: No models
loaded`` milliseconds later.  :func:`ensure_model_loaded` waits for the
load to finish, or fails with an actionable message when it cannot.

Only providers that can load models (today: LM Studio) go through
this; every other provider keeps its old fire-and-forget behaviour.
"""

from __future__ import annotations

import logging
import threading
import time

from skim_this.llm.base import Cancelled
from skim_this.llm.providers.base import Provider
from skim_this.llm.selection import NoModelError

_log = logging.getLogger("skim_this.llm.auto_load")

#: How long to wait, at most, for an accepted load to reach memory.
LOAD_WAIT = 300.0
#: How often to poll the server while waiting.
POLL_EVERY = 1.0
#: After a refused load, how long to keep checking that the server did
#: not actually load the model anyway before reporting the refusal.
REFUSE_GRACE = 5.0


def _is_loaded(provider: Provider, model: str) -> bool:
    """``True`` when *model* is in memory; ``False`` when it cannot be told."""
    try:
        loaded = provider.loaded_models()
    except Exception:
        return False
    return loaded is not None and model in loaded


def _check_cancelled(cancel: threading.Event | None) -> None:
    """Raise :class:`Cancelled` once the user pressed Stop.

    The wait loops below run for minutes on a slow load (user,
    2026-12-10: the header pill's ⏹ seemed to do nothing while the model
    was loading) — the job only ends with its ``cancelled`` terminal when
    something consults the event, so every wait point does.
    """
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def ensure_model_loaded(
    provider: Provider,
    model: str,
    *,
    wait: float = LOAD_WAIT,
    poll: float = POLL_EVERY,
    refuse_grace: float = REFUSE_GRACE,
    cancel: threading.Event | None = None,
) -> None:
    """Make sure *model* is in memory on *provider* before returning.

    * The provider cannot report what is loaded (no such method, or the
      server does not answer) → one best-effort ``load_model`` call
      without waiting — the old behaviour, kept so a down server or an
      old server never gets slower or noisier than before.
    * *model* is already loaded → return at once.
    * The load is refused (the server answered, but the model does not
      come up) → after *refuse_grace* seconds raise a
      :class:`NoModelError` that says what to do (load it in the
      developer page / ``lms load``, or name a model with ``--model``).
    * The load is accepted → poll until *model* is in memory; when
      *wait* seconds pass without it, raise a :class:`NoModelError`
      (the model may not fit in memory).
    * *cancel* (the job's Stop event) set at any wait point → raise
      :class:`Cancelled`: pressing Stop ends the job within a poll
      instead of waiting the load out (user, 2026-12-10).
    """
    loaded = None
    try:
        loaded = provider.loaded_models()
    except Exception:
        loaded = None  # no such method or no answer: old behaviour

    _log.debug("ensure_model_loaded: model=%s loaded_models=%s", model, loaded)

    if loaded is None:
        _log.debug("ensure_model_loaded: loaded_models returned None, fire-and-forget load")
        _check_cancelled(cancel)
        try:
            provider.load_model(model)
        except Exception:
            pass
        return

    if model in loaded:
        _log.debug("ensure_model_loaded: model already loaded")
        return

    # No model is loaded.  Wait briefly and check again — the model might
    # be loading from a recent request (e.g. OpenCode just loaded it) and
    # LM Studio has not yet reflected that in ``/api/v0/models``.
    _log.debug("ensure_model_loaded: no model loaded, waiting briefly")
    for _ in range(10):
        _check_cancelled(cancel)
        time.sleep(poll)
        loaded = provider.loaded_models()
        if loaded and model in loaded:
            _log.debug("ensure_model_loaded: model loaded after brief wait")
            return
        if loaded is None:
            # Server became unreachable — fall through to load_model
            break

    _check_cancelled(cancel)
    ack = None
    try:
        ack = provider.load_model(model)
    except Exception:
        ack = None

    _log.debug("ensure_model_loaded: ack=%s", ack)

    if ack is None:
        # The server answered but did not accept the load.  Give it a
        # short grace (the state can change behind us), then fail with
        # the diagnosis.
        _log.debug("ensure_model_loaded: load refused, polling for %s s grace", refuse_grace)
        deadline = time.monotonic() + refuse_grace
        polls = 0
        while time.monotonic() < deadline:
            _check_cancelled(cancel)
            polls += 1
            time.sleep(poll)
            if _is_loaded(provider, model):
                _log.debug("ensure_model_loaded: model loaded during grace (poll %d)", polls)
                return
        raise NoModelError(
            f"The server at {provider.base_url} refused to load "
            f"'{model}'.\n"
            f"  Load it in the developer page (or `lms load {model}`),\n"
            f"  or specify a model that is already loaded with --model."
        )

    # Accepted: the load runs in the background.  Poll until it is in
    # memory — a large model can take minutes to come up.
    _log.debug("ensure_model_loaded: load accepted (%s), polling for up to %s s", ack, wait)
    deadline = time.monotonic() + wait
    polls = 0
    while time.monotonic() < deadline:
        _check_cancelled(cancel)
        polls += 1
        time.sleep(poll)
        if _is_loaded(provider, model):
            _log.debug("ensure_model_loaded: model loaded (poll %d)", polls)
            return
        if polls % 10 == 0:
            _log.debug("ensure_model_loaded: still waiting (poll %d, %.0fs elapsed)", polls, time.monotonic() - (deadline - wait))
    raise NoModelError(
        f"Model '{model}' was not in memory within {wait:.0f}s "
        f"of the server accepting the load.\n"
        f"  It may not fit in available memory — check the LM Studio\n"
        f"  developer page, or specify a smaller model with --model."
    )
