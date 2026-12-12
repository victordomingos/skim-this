"""32d — the web GUI's settings screen: what the page saves, and how it wins.

The page's settings live in the one database (``storage.STORE_FILE``) in the
data folder (:func:`settings_path`), as a :class:`WebSettings` object read with
:func:`load` and written with :func:`save`.  They never hold the API key:
the key always comes from the ``LLM_API_KEY`` environment variable (or its
default), through :func:`effective`.

The precedence is ``config.resolve`` (imported here as
``resolve_settings``), not a second copy of the rule: what is chosen on the
page beats the ``LLM_*`` environment variables, which beat the built-in
defaults.

:func:`list_models` asks the effective provider for its model list (built
with ``get_provider``) and never loads a model: the settings screen lists,
and only lists.

38a adds ``servers``: for each provider, the address and the model last used
with it, so choosing another provider on the page does not mean typing the
address and choosing the model again.  A :class:`WebSettings` with a provider
always holds that provider's entry, made from its own ``api_base`` and
``model`` (which win over an older entry for the same provider); the other
entries are kept as given.  ``from_data`` and :func:`load` read it, and
:func:`to_data` writes it back as plain JSON objects.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from skim_this.api import (
    LANGUAGES,
    SIZES,
    LlmSettings,
    SectionsError,
    STORE_FILE,
    available_providers,
    get_provider,
    parse_sections,
    provider_chosen,
    resolve_data_dir,
    resolve_settings,
)
from skim_this.storage import SCHEMA_SETTINGS as SCHEMA_SETTINGS_DDL

__all__ = (
    "SETTINGS_FILE",
    "WebSettings",
    "SettingsError",
    "from_data",
    "to_data",
    "settings_path",
    "load",
    "save",
    "effective",
    "list_models",
    "automatic",
)

SETTINGS_FILE = "web-settings.json"

#: Seconds to wait for other writers instead of failing.
_BUSY_TIMEOUT = 5.0


@dataclass(frozen=True)
class WebSettings:
    """What the settings screen saved.

    ``None`` means "not chosen on the page": the ``LLM_*`` environment
    variables and the built-in defaults apply instead (see
    :func:`effective`).  ``sections`` is the tuple
    ``parse_sections`` gives (canonical names, in order).

    ``servers`` (38a) is the per-provider memory: for each provider, the
    address and the model last used with it, as
    ``{"<provider>": {"api_base": …, "model": …}}`` (each ``None`` when never
    set).  A setting with a provider always holds that provider's entry, made
    from its own ``api_base`` and ``model`` (which win over an older entry for
    the same provider); the other entries are kept as given, and with no
    provider nothing is added (``servers`` is empty by default).
    """

    provider: str | None = None
    api_base: str | None = None
    model: str | None = None
    think: bool = False
    max_tokens: int | None = None
    lang: str | None = None
    size: str = "l"
    sections: tuple[str, ...] = ("summary", "keypoints")
    servers: dict[str, dict[str, str | None]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # The rule once, where every WebSettings is made: the constructor,
        # from_data and load all go through it.  A setting with a provider
        # always holds that provider's entry, equal to its own address and
        # model (which win over an older entry for the same provider); with no
        # provider nothing is added.  The copy keeps the instance off the
        # shared empty default.
        servers = dict(self.servers)
        if self.provider is not None:
            servers[self.provider] = {"api_base": self.api_base, "model": self.model}
        object.__setattr__(self, "servers", servers)


class SettingsError(ValueError):
    """A value the page sent that no setting accepts.

    Attributes:
        field: The name of the rejected setting (the key as the page sends
            it).
    """

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


# ── one validator per setting: None → the default, a value → checked ─────────


def _provider(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SettingsError("provider")
    name = value.strip().lower()
    if not name:
        return None
    if name not in available_providers():
        raise SettingsError("provider")
    return name


def _api_base(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SettingsError("api_base")
    base = value.strip()
    if not base:
        return None
    if not (base.startswith("http://") or base.startswith("https://")):
        raise SettingsError("api_base")
    return base


def _model(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SettingsError("model")
    model = value.strip()
    return model or None


def _think(value: Any) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise SettingsError("think")
    return value


def _max_tokens(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError("max_tokens")
    if value < 1:
        raise SettingsError("max_tokens")
    return value


def _lang(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SettingsError("lang")
    code = value.strip().lower()
    if not code:
        return None
    if code not in LANGUAGES:
        raise SettingsError("lang")
    return code


def _size(value: Any) -> str:
    if value is None:
        return "l"
    if not isinstance(value, str):
        raise SettingsError("size")
    size = value.strip().lower()
    if not size:
        return "l"
    if size not in SIZES:
        raise SettingsError("size")
    return size


def _sections(value: Any) -> tuple[str, ...]:
    if value is None:
        return ("summary", "keypoints")
    if (not isinstance(value, list) or not value
            or not all(isinstance(name, str) for name in value)):
        raise SettingsError("sections")
    try:
        return parse_sections(",".join(value))
    except SectionsError:
        raise SettingsError("sections") from None


def _servers(value: Any) -> dict[str, dict[str, str | None]]:
    """The per-provider memory (38a).

    ``None`` gives the default: nothing remembered.  The value must be an
    object whose keys are known providers (stripped, lower-cased, as
    :func:`_provider`) and whose values are objects with ``api_base`` and
    ``model`` (blank or missing counts as ``None``, else checked by the
    top-level validators).  Every failure is named ``servers``.
    """
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SettingsError("servers")
    servers: dict[str, dict[str, str | None]] = {}
    for key, entry in value.items():
        if not isinstance(key, str) or not isinstance(entry, Mapping):
            raise SettingsError("servers")
        try:
            name = _provider(key)
            if name is None:
                raise SettingsError("servers")  # a key that names no known provider
            base = _api_base(entry.get("api_base"))
            model = _model(entry.get("model"))
        except SettingsError:
            raise SettingsError("servers") from None
        servers[name] = {"api_base": base, "model": model}
    return servers


_FIELDS: tuple[tuple[str, Any], ...] = (
    ("provider", _provider),
    ("api_base", _api_base),
    ("model", _model),
    ("think", _think),
    ("max_tokens", _max_tokens),
    ("lang", _lang),
    ("size", _size),
    ("sections", _sections),
    ("servers", _servers),
)

_DEFAULTS: dict[str, Any] = {name: getattr(WebSettings(), name) for name, _ in _FIELDS}


# ── the page's object, and the file ──────────────────────────────────────────


def from_data(data: Mapping[str, Any]) -> WebSettings:
    """Strict: what the page sends (a JSON object).

    Missing keys take the default and unknown keys are ignored.  A string
    is stripped, and a blank one (like ``None``) counts as not chosen.
    Each value must fit its setting, else :class:`SettingsError` names the
    field.
    """
    if not isinstance(data, Mapping):
        raise SettingsError("data")
    return WebSettings(**{name: validate(data.get(name)) for name, validate in _FIELDS})


def to_data(settings: WebSettings) -> dict:
    """The settings as a JSON-safe object (``sections`` as a list).

    ``from_data`` of the result gives the same settings back.
    """
    return {
        "provider": settings.provider,
        "api_base": settings.api_base,
        "model": settings.model,
        "think": settings.think,
        "max_tokens": settings.max_tokens,
        "lang": settings.lang,
        "size": settings.size,
        "sections": list(settings.sections),
        "servers": {name: {"api_base": entry["api_base"], "model": entry["model"]}
                    for name, entry in settings.servers.items()},
    }


def settings_path(data_dir: str | Path | None = None) -> Path:
    """The one database file (``storage.STORE_FILE``) that holds the
    settings: in *data_dir*, else in the standard data folder
    (``config.data_dir()``)."""
    base = Path(data_dir) if data_dir is not None else resolve_data_dir()
    return base / STORE_FILE


def load(path: str | Path) -> WebSettings:
    """Read the settings, leniently.

    A missing, unreadable or non-database file gives the defaults; so does
    a bad row.  A bad field takes its default; the other fields are kept.
    """
    path = Path(path)
    if not path.is_file():
        return WebSettings()
    try:
        conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'web'"
            ).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return WebSettings()
    if row is None:
        return WebSettings()
    try:
        data: Any = json.loads(row[0])
    except ValueError:
        return WebSettings()
    if not isinstance(data, dict):
        return WebSettings()
    values: dict[str, Any] = {}
    for name, validate in _FIELDS:
        try:
            values[name] = validate(data.get(name))
        except SettingsError:
            values[name] = _DEFAULTS[name]
    return WebSettings(**values)


def save(path: str | Path, settings: WebSettings) -> None:
    """Write the settings into the one database, creating the folders.

    The settings go in as one JSON text in the ``settings`` table (row
    ``web``); SQLite's transaction is the atomicity guarantee (the file
    never holds a half-written document, and no temporary file is left
    behind).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT)
    try:
        conn.execute(SCHEMA_SETTINGS_DDL)
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('web', ?)",
            (json.dumps(to_data(settings)),),
        )
        conn.commit()
    finally:
        conn.close()


# ── what the settings mean ───────────────────────────────────────────────────


def effective(
    settings: WebSettings,
    *,
    env: Mapping[str, str] | None = None,
    api_key: str | None = None,
) -> LlmSettings:
    """The LLM settings these page settings produce.

    The precedence is :func:`resolve_settings` (``config.resolve``): what
    is chosen on the page beats the ``LLM_*`` variables, which beat the
    defaults.  *api_key* (for example from the session) overrides the
    ``LLM_API_KEY`` variable — the key never comes from the file.  *env* is
    the process environment when ``None``.  Raises ``ValueError`` (naming
    the variable) when an ``LLM_*`` variable the page did not override is
    unparseable.
    """
    return resolve_settings(
        provider=settings.provider,
        model=settings.model,
        api_base=settings.api_base,
        api_key=api_key,
        max_tokens=settings.max_tokens,
        env=env,
    )


def list_models(
    settings: WebSettings,
    *,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """The models the effective provider can run, listed — never loaded.

    The provider is built from the effective settings (``get_provider``
    with the resolved base URL and key, 10 s timeout); a provider whose
    ``capabilities.can_list_models`` is false gives ``[]`` without a
    request.  *env* is the process environment when ``None``.
    """
    llm = effective(settings, env=env)
    provider = get_provider(llm.provider, base_url=llm.api_base,
                            api_key=llm.api_key, timeout=10)
    if not provider.capabilities.can_list_models:
        return []
    return provider.list_models()


def automatic(
    settings: WebSettings,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Whether the effective settings have no provider, base URL or model.

    The rule is the same as the CLI's: no provider chosen (``provider_chosen``
    with the saved provider and *env*), no base URL (saved or ``LLM_API_BASE``),
    and no model (saved or ``LLM_MODEL``).  Returns ``True`` when all three are
    absent, ``False`` otherwise.  *env* is the process environment when ``None``.
    """
    from skim_this.config import env_value
    return (not provider_chosen(settings.provider, env=env)
            and not settings.api_base
            and env_value("LLM_API_BASE", env) is None
            and not settings.model
            and env_value("LLM_MODEL", env) is None)
