"""``skim_this.config``: one place that reads the environment.

The ``LLM_*`` variables feed :func:`resolve` (the LLM session settings);
``SKIM_CACHE_DIR`` and ``SKIM_DATA_DIR`` feed :func:`cache_dir` and
:func:`data_dir` (the cache and data folders of :mod:`skim_this.cache`).

Rule: option > environment variable > default.  An empty (or blank) value
counts as not set, for options and variables alike.  Only the entry points
(the CLI, ``--version``, a future GUI) call it; the library takes explicit
values.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .cache import default_cache_dir, default_data_dir

__all__ = ("env_value", "resolve", "provider_chosen", "LlmSettings",
           "ENV_VARS", "DEFAULT_PROVIDER", "DEFAULT_API_KEY",
           "_max_tokens_display", "_provider_option",
           "cache_dir", "data_dir", "context_tokens")

ENV_VARS: tuple[str, ...] = (
    "LLM_PROVIDER", "LLM_MODEL", "LLM_API_BASE", "LLM_API_KEY",
    "LLM_MAX_TOKENS",
)
DEFAULT_PROVIDER = "lmstudio"
DEFAULT_API_KEY = "no-key"


@dataclass(frozen=True)
class LlmSettings:
    """Resolved LLM settings from option / env / default.

    ``max_tokens`` is the reply limit in tokens: the ``--max-tokens``
    option, else ``LLM_MAX_TOKENS``, else ``None`` (the LLM layer
    supplies its own default).
    """

    provider: str
    model: str | None
    api_base: str | None
    api_key: str
    max_tokens: int | None = None


def env_value(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """Return the stripped value of *name* from *env*, or ``None``.

    Returns ``None`` when the variable is missing, empty, or blank after
    stripping.
    """
    value = (env if env is not None else os.environ).get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def context_tokens(env: Mapping[str, str] | None = None) -> int | None:
    """``LLM_CONTEXT_TOKENS``: the operator's hint about the model context.

    Feeds the chat budget (:func:`skim_this.llm.budget.chat_context_chars`)
    for servers that do not report ``context_length`` (OpenAI-compatible in
    general, ``custom``).  A blank, invalid or non-positive value is
    ``None`` — this is a hint, not a setting: a typo must not break the
    chat.
    """
    raw = env_value("LLM_CONTEXT_TOKENS", env)
    if raw is None:
        return None
    try:
        tokens = int(raw)
    except ValueError:
        return None
    return tokens if tokens > 0 else None


def provider_chosen(
    option: str | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Whether the user chose a provider (option or env var, non-blank).

    Returns ``True`` when *option* is non-blank after stripping, or when
    the ``LLM_PROVIDER`` variable is set and non-blank.  Blank counts as
    not set for option and variable alike.  The *env* argument defaults
    to ``os.environ`` when ``None``.
    """
    if option is not None:
        stripped = option.strip()
        if stripped:
            return True
    return env_value("LLM_PROVIDER", env) is not None


def _max_tokens(
    option: int | None,
    env: Mapping[str, str] | None,
) -> int | None:
    """The reply limit in tokens: *option* (a positive number), else the
    ``LLM_MAX_TOKENS`` variable (a positive whole number; blank counts as
    not set), else ``None``.  A value below 1 raises ``ValueError``
    naming the source."""
    if option is not None:
        if option < 1:
            raise ValueError(
                f"--max-tokens must be a positive number (got {option})"
            )
        return option
    raw = env_value("LLM_MAX_TOKENS", env)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        value = 0  # not a whole number: treat as below 1
    if value < 1:
        raise ValueError(
            f"LLM_MAX_TOKENS must be a positive number (got {raw!r})"
        )
    return value


def _max_tokens_display(raw: str | None) -> str:
    """Display text for a ``LLM_MAX_TOKENS`` value.

    Returns ``"not set"`` when *raw* is ``None`` (unset or blank).  Returns
    the stripped value when it is a positive whole number (1 or more).  Otherwise
    returns ``f"{raw} (invalid: not a positive whole number)"``.
    """
    if raw is None:
        return "not set"
    try:
        value = int(raw)
    except ValueError:
        return f"{raw} (invalid: not a positive whole number)"
    if value < 1:
        return f"{raw} (invalid: not a positive whole number)"
    return raw


def _provider_option(
    option: str | None,
    env: Mapping[str, str] | None,
) -> str:
    """The provider: *option* (non-blank after strip), else ``LLM_PROVIDER``
    (stripped), else ``DEFAULT_PROVIDER``, lower-cased.  Blank counts as not
    set.  The *env* argument defaults to ``os.environ`` when ``None``."""
    if option is not None:
        stripped = option.strip()
        if stripped:
            return stripped.lower()
    val = env_value("LLM_PROVIDER", env)
    if val is not None:
        return val.lower()
    return DEFAULT_PROVIDER


def resolve(
    *,
    provider: str | None = None,
    model: str | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    max_tokens: int | None = None,
    env: Mapping[str, str] | None = None,
) -> LlmSettings:
    """Resolve LLM settings from options, environment, and defaults.

    For each field: the option, else the variable, else the default.  A
    blank option counts as not given.  Values are stripped; the
    provider is lower-cased.  *max_tokens* follows the same rule with
    ``LLM_MAX_TOKENS`` (a positive whole number; a value below 1 raises
    ``ValueError``), else ``None``.  *env* is the process environment
    when ``None``.
    """
    def _pick(
        opt: str | None,
        var: str,
        default: str | None,
    ) -> str | None:
        """Prefer *opt* (non-blank), else the env variable, else *default*."""
        if opt is not None:
            stripped = opt.strip()
            if stripped:
                return stripped
        val = env_value(var, env)
        if val is not None:
            return val
        return default

    return LlmSettings(
        provider=_provider_option(provider, env),
        model=_pick(model, "LLM_MODEL", None),
        api_base=_pick(api_base, "LLM_API_BASE", None),
        api_key=_pick(api_key, "LLM_API_KEY", DEFAULT_API_KEY),
        max_tokens=_max_tokens(max_tokens, env),
    )


def _folder(
    variable: str,
    default: Callable[..., Path],
    *,
    env: Mapping[str, str] | None,
    platform: str | None,
    home: str | Path | None,
) -> Path:
    """The value of *variable* when set (a blank value counts as not set;
    ``~`` is expanded); otherwise ``default(platform, env, home)``.  What
    is not given comes from the running system: ``os.environ``,
    ``sys.platform`` and ``Path.home()``."""
    value = env_value(variable, env)
    if value is not None:
        return Path(value).expanduser()
    return default(
        platform=sys.platform if platform is None else platform,
        env=os.environ if env is None else env,
        home=Path.home() if home is None else Path(home),
    )


def cache_dir(
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: str | Path | None = None,
) -> Path:
    """The cache folder: the value of ``SKIM_CACHE_DIR`` when set (a blank
    value counts as not set; ``~`` is expanded), else the standard cache
    folder for the platform (:func:`skim_this.cache.default_cache_dir`).
    The YouTube cache itself lives in the data folder's one database
    (``storage.STORE_FILE``); this folder is where the web GUI keeps its
    thumbnails and, once, the migration source of the legacy
    ``youtube.sqlite``.  ``env=None`` is ``os.environ``; likewise
    *platform* is ``sys.platform`` and *home* is ``Path.home()`` when not
    given."""
    return _folder("SKIM_CACHE_DIR", default_cache_dir,
                   env=env, platform=platform, home=home)


def data_dir(
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: str | Path | None = None,
) -> Path:
    """The data folder (persistent, user-meaningful files): the value of
    ``SKIM_DATA_DIR`` when set (a blank value counts as not set;
    ``~`` is expanded), else the standard data folder for the platform
    (:func:`skim_this.cache.default_data_dir`).  ``env=None`` is
    ``os.environ``; likewise *platform* is ``sys.platform`` and *home* is
    ``Path.home()`` when not given."""
    return _folder("SKIM_DATA_DIR", default_data_dir,
                   env=env, platform=platform, home=home)
