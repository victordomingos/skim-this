"""Environment information for ``--version`` and a future "About" box.

No Rich, no Typer: the dataclasses and ``format_environment`` produce
plain text that any consumer (CLI, GUI) can display as-is.
``environment_info()`` performs no network I/O and imports nothing
heavy (``importlib.metadata`` is imported lazily; the MLX availability
check uses ``importlib.util.find_spec`` without importing the engine).
"""

from __future__ import annotations

import dataclasses
import platform
import sys
from collections.abc import Callable, Mapping

from skim_this import config

__all__ = [
    "EnvironmentInfo",
    "PackageInfo",
    "ProviderInfo",
    "environment_info",
    "format_environment",
]

# Display name → distribution name for the required (core) packages.
_CORE: tuple[tuple[str, str], ...] = (
    ("Typer", "typer"),
    ("Rich", "rich"),
    ("httpx", "httpx"),
    ("yt-dlp", "yt-dlp"),
    ("youtube-transcript-api", "youtube-transcript-api"),
)

_MLX_HINT = "pip install 'skim-this[mlx]'; Apple Silicon only"

# Distribution names for the optional (extra) packages.
_EXTRAS: tuple[tuple[str, str], ...] = (
    ("mlx-lm", _MLX_HINT),
    ("mlx", _MLX_HINT),
)



_NOT_SET = "not set"


@dataclasses.dataclass(frozen=True)
class PackageInfo:
    """A single package: display name, installed version, install hint.

    ``version`` is ``None`` when the package is not installed.
    ``hint`` is the install hint for optional packages, ``None`` for
    core packages.
    """

    name: str
    version: str | None
    hint: str | None


@dataclasses.dataclass(frozen=True)
class ProviderInfo:
    """A known LLM provider as seen by the "About" display.

    ``available`` is ``None`` for server providers (they are never
    contacted) and the provider's ``is_available()`` result for
    in-process providers.  ``selected`` is ``True`` for the provider a
    run would use (``LLM_PROVIDER`` lower-cased, else ``lmstudio``).
    """

    name: str
    has_server: bool
    base_url: str | None
    available: bool | None
    selected: bool


@dataclasses.dataclass(frozen=True)
class EnvironmentInfo:
    """Facts about the running environment, in display order."""

    version: str
    location: str
    python_version: str
    python_executable: str
    free_threaded: bool
    platform: str
    packages: tuple[PackageInfo, ...]
    extras: tuple[PackageInfo, ...]
    providers: tuple[ProviderInfo, ...]
    settings: tuple[tuple[str, str], ...]


def _default_version_of(distribution: str) -> str | None:
    """``importlib.metadata.version`` or ``None`` when not installed."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


def _platform_string() -> str:
    """``macOS <mac_ver> <machine>`` on macOS, else ``<system> <release> <machine>``."""
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]} {platform.machine()}"
    return f"{platform.system()} {platform.release()} {platform.machine()}"


def _free_threaded() -> bool:
    """``True`` when this build runs without the GIL (Python 3.13+)."""
    gil_enabled = getattr(sys, "_is_gil_enabled", None)
    return gil_enabled is not None and not gil_enabled()


def _setting_value(name: str, env: Mapping[str, str]) -> str:
    """The display value for a setting: ``not set`` when unset.

    ``LLM_API_KEY`` is only ever ``set`` or ``not set`` — never its value.
    """
    if name == "LLM_API_KEY":
        return "set" if config.env_value(name, env) is not None else _NOT_SET
    if name == "LLM_MAX_TOKENS":
        return config._max_tokens_display(config.env_value("LLM_MAX_TOKENS", env))
    val = config.env_value(name, env)
    return _NOT_SET if val is None else val


def environment_info(
    *,
    env: Mapping[str, str] | None = None,
    version_of: Callable[[str], str | None] | None = None,
    argv0: str | None = None,
) -> EnvironmentInfo:
    """Collect the environment facts for the "About" display.

    *env* is the process environment by default, *version_of* maps a
    distribution name to its version (or ``None``) using
    ``importlib.metadata`` by default, and *argv0* is ``sys.argv[0]``
    by default.  No network I/O, no heavy imports.
    """
    if version_of is None:
        version_of = _default_version_of
    if argv0 is None:
        argv0 = sys.argv[0]

    from skim_this import __version__
    from skim_this.llm.providers import available_providers, get_provider

    packages = tuple(
        PackageInfo(display, version_of(dist), None) for display, dist in _CORE
    )
    extras = tuple(
        PackageInfo(name, version_of(name), hint) for name, hint in _EXTRAS
    )

    selected = config._provider_option(None, env)

    providers = tuple(
        ProviderInfo(
            name=provider.name,
            has_server=provider.capabilities.has_server,
            base_url=provider.base_url,
            available=None
            if provider.capabilities.has_server
            else provider.is_available(),
            selected=(provider.name == selected),
        )
        for provider in (get_provider(name) for name in available_providers())
    )

    settings = tuple((name, _setting_value(name, env)) for name in config.ENV_VARS)

    return EnvironmentInfo(
        version=__version__,
        location=argv0,
        python_version=platform.python_version(),
        python_executable=sys.executable,
        free_threaded=_free_threaded(),
        platform=_platform_string(),
        packages=packages,
        extras=extras,
        providers=providers,
        settings=settings,
    )


def _package_line(package: PackageInfo) -> str:
    if package.version is None:
        if package.hint is not None:
            return f"  - {package.name} missing ({package.hint})"
        return f"  - {package.name} missing"
    return f"  - {package.name} {package.version}"


def _provider_line(provider: ProviderInfo) -> str:
    if provider.has_server:
        detail = f"{provider.base_url}  (server, not checked)"
    else:
        detail = (
            "in-process, available"
            if provider.available
            else "in-process, not available"
        )
    line = f"  - {provider.name:<10}{detail}"
    if provider.selected:
        line += "  [selected]"
    return line


def format_environment(info: EnvironmentInfo) -> str:
    """Render *info* as plain text (ends with a newline)."""
    lines: list[str] = [
        f"Skim This {info.version}",
        "",
        "Running environment:",
        f"  - Location: {info.location}",
    ]
    free = " (free-threaded)" if info.free_threaded else ""
    lines.append(
        f"  - Python {info.python_version}{free} ({info.python_executable})"
    )
    lines.append(f"  - Platform: {info.platform}")
    lines.append("")
    lines.append("Packages:")
    lines.extend(_package_line(p) for p in info.packages)
    lines.append("")
    lines.append("Optional packages:")
    lines.extend(_package_line(p) for p in info.extras)
    lines.append("")
    lines.append("Providers:")
    lines.extend(_provider_line(p) for p in info.providers)
    lines.append("")
    lines.append("Settings (environment):")
    lines.extend(f"  - {name}: {value}" for name, value in info.settings)
    return "\n".join(lines) + "\n"
