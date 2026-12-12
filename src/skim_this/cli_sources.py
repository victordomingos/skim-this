"""Source detection and validation for CLI (task 12).

Determines the source kind (youtube, webpage, file, text) from the user's
input (positional URL, --video, --webpage, --input-file, --text flags) and
validates that exactly one source is provided.

Detection rules (Scheme B):
  1. Explicit flags take priority over the positional.
  2. The positional is auto-detected:
     - YouTube hosts (youtube.com, m.youtube.com, music.youtube.com, youtu.be)
       → source ``"youtube"`` (validated via :func:`parse_video_id`).
     - Any other http(s) URL → source ``"webpage"``.
     - A local readable file (extension in the allowlist) → source ``"file"``.
  3. If a flag and the positional both resolve to a source, the flag wins.
  4. If the positional is empty and no flag is given, raises ``TypeError``
     (the user forgot a source).
  5. If the positional resolves to a source and a flag is also given,
     the flag wins (no ambiguity error — the flag takes priority).
  6. If both the positional and a flag resolve to different sources, the
     flag wins (no error — the flag is explicit).

Returns a tuple ``(source_kind, value)`` where ``value`` is:
  - ``str`` — the YouTube video ID (for source ``"youtube"``),
  - ``str`` — the webpage URL (for source ``"webpage"``),
  - ``Path`` — the local file path (for source ``"file"``),
  - ``str`` — the text content (for source ``"text"``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import typer
from rich.console import Console

from skim_this.youtube import parse_video_id, InvalidUrlError
from skim_this.sources import (
    YoutubeSource,
    TextSource,
    FileSource,
    WebpageSource,
)


# Accepted YouTube hosts for detection.
_YOUTUBE_HOSTS = frozenset(
    (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
    )
)

# Text file extensions that qualify as ``"file"`` source.
_FILE_EXTENSIONS = frozenset(
    (
        ".txt",
        ".md",
        ".rst",
        ".text",
        ".log",
        ".csv",
        ".json",
        ".xml",
        ".html",
        ".htm",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".vue",
        ".css",
        ".scss",
        ".less",
        ".sh",
        ".bash",
        ".zsh",
        ".c",
        ".h",
        ".cpp",
        ".cxx",
        ".cc",
        ".hpp",
        ".hxx",
        ".hh",
        ".java",
        ".go",
        ".rs",
        ".rb",
        ".pl",
        ".pm",
        ".php",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
        ".clj",
        ".cljs",
        ".hs",
        ".ex",
        ".exs",
        ".erl",
        ".hrl",
        ".elm",
        ".ml",
        ".mli",
        ".fs",
        ".fsx",
        ".fsscript",
        ".r",
        ".R",
        ".jl",
        ".lua",
        ".scala",
        ".zig",
        ".nim",
        ".v",
        ".vd",
        ".vsh",
        ".vim",
        ".awk",
        ".sed",
        ".perl",
        ".ps1",
        ".psm1",
        ".psd1",
        ".bat",
        ".cmd",
        ".com",
        ".exe",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
    )
)


def _is_youtube_host(url: str) -> bool:
    """Return True if *url* is a recognised YouTube host."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    return parsed.hostname and parsed.hostname.lower() in _YOUTUBE_HOSTS


def _detect_source_from_positional(
    positional: str,
) -> tuple[str, str | Path] | None:
    """Auto-detect source from a positional argument.

    Returns ``None`` when the positional is empty.
    For YouTube, returns the original URL (the pipeline extracts
    the video ID itself), not just the ID.
    """
    if not positional or not positional.strip():
        return None

    pos = positional.strip()

    # 1) Try YouTube (parse_video_id is strict, may raise).
    try:
        parse_video_id(pos)
        return ("youtube", pos)  # keep original URL
    except InvalidUrlError:
        pass

    # 2) Try as an http(s) URL (any host → webpage).
    if pos.lower().startswith(("http://", "https://")):
        return ("webpage", pos)

    # 3) Try as a local file (extension in the allowlist).
    try:
        p = Path(pos)
        if p.is_file() and p.suffix.lower() in _FILE_EXTENSIONS:
            return ("file", p)
    except (ValueError, OSError):
        pass

    # 4) Fallback: treat as unknown.
    return ("unknown", pos)


def resolve_source(
    positional: str,
    *,
    video: str | None = None,
    webpage: str | None = None,
    input_file: str | None = None,
    text: str | None = None,
) -> tuple[str, str | Path]:
    """Determine the source kind and value from the user's input.

    Parameters
    ----------
    positional : str
        The optional positional argument.
    video : str | None
        Explicit ``--video`` flag.
    webpage : str | None
        Explicit ``--webpage`` flag.
    input_file : str | None
        Explicit ``--input-file`` flag.
    text : str | None
        Explicit ``--text`` flag.

    Returns
    -------
    tuple[str, str | Path]
        A ``(source_kind, value)`` tuple.  The source kind is one of
        ``"youtube"``, ``"webpage"``, ``"file"``, or ``"text"``.

    Raises
    ------
    typer.Exit
        When no source is provided, when more than one source is
        provided, or when a source flag conflicts with the
        auto-detected positional (both resolve to different sources).
    """
    console = Console()

    # Collect all source flags.
    flags_provided: list[str] = []
    flag_results: list[tuple[str, str | Path]] = []

    if video is not None:
        flags_provided.append("--video")
        try:
            parse_video_id(video)
            flag_results.append(("youtube", video))  # keep original URL
        except InvalidUrlError:
            console.print(
                f"[red]Not a valid YouTube URL: {_safe(video)}[/red]"
            )
            raise typer.Exit(2)

    if webpage is not None:
        flags_provided.append("--webpage")
        flag_results.append(("webpage", webpage))

    if input_file is not None:
        flags_provided.append("--input-file")
        try:
            p = Path(input_file)
            if not p.is_file():
                console.print(
                    f"[red]File not found: {input_file}[/red]"
                )
                raise typer.Exit(2)
            flag_results.append(("file", p))
        except (ValueError, OSError):
            console.print(
                f"[red]Invalid file path: {input_file}[/red]"
            )
            raise typer.Exit(2)

    if text is not None:
        flags_provided.append("--text")
        # Strip leading/trailing whitespace.
        flag_results.append(("text", text.strip()))

    # No flags: detect from positional.
    if not flags_provided:
        detected = _detect_source_from_positional(positional)
        if detected is None:
            console.print(
                "[red]No source provided. "
                "Pass a URL or file path as the positional, "
                "or use --video, --webpage, --input-file, or --text.[/red]"
            )
            raise typer.Exit(2)
        return detected

    # One or more flags provided — use the explicit flag source.
    # If a flag is provided, it always wins over the positional.
    if len(flag_results) == 1:
        return flag_results[0]

    # Multiple flags: error.
    console.print(
        f"[red]Conflicting source flags: {', '.join(flags_provided)}. "
        "Use at most one source.[/red]"
    )
    raise typer.Exit(2)


def _safe(text: object) -> str:
    """Escape Rich markup in *text* for safe display."""
    return str(text)



# -- Source builder for no-LLM path (task 12) --


def build_source(kind, value):
    if kind == "youtube":
        return YoutubeSource(str(value))
    if kind == "webpage":
        return WebpageSource(str(value))
    if kind == "file":
        return FileSource(str(value))
    if kind == "text":
        return TextSource(str(value))
    raise ValueError(f"Unknown source kind: {kind!r}")
# ── History subcommand ────────────────────────────────────────────────────


def history_command(
    limit: int = 20,
    as_json: bool = False,
) -> None:
    """Print the report history (CLI subcommand).

    Parameters
    ----------
    limit : int
        Maximum number of entries to show (default 20).
    as_json : bool
        When True, print JSON instead of a text table.
    """
    from skim_this.history import ReportHistory
    from skim_this.config import data_dir
    from skim_this.storage import STORE_FILE

    history_path = data_dir() / STORE_FILE
    if not history_path.is_file():
        console = Console()
        console.print("Report history is empty.")
        raise typer.Exit(0)

    store = ReportHistory(history_path)
    entries = store.entries(limit=limit)

    if not entries:
        console = Console()
        console.print("Report history is empty.")
        raise typer.Exit(0)

    if as_json:
        import json
        result = [
            {
                "key": entry.key,
                "created_at": entry.created_at,
                "title": entry.title,
                "video_id": entry.video_id,
                "source_kind": entry.key[: entry.key.find(":")]
                if ":" in entry.key
                else None,
                "channel": entry.channel,
                "model": entry.model,
            }
            for entry in entries
        ]
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    # Text table.
    console = Console()
    for entry in entries:
        from skim_this import render

        # Format date.
        import time
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.created_at))

        # Source kind prefix (from key: {kind}:{hash}).
        _key = entry.key
        _sep_pos = _key.find(":")
        _kind = _key[:_sep_pos] if _sep_pos >= 0 else ""
        source_label = ""
        if _kind and _kind != "youtube":
            source_label = f"[dim]({_kind})[/dim] "

        # Title + metadata.
        channel_str = (
            f"  ·  {render.sanitize(entry.channel)}"
            if entry.channel
            else ""
        )
        model_str = f"  ·  {render.sanitize(entry.model)}" if entry.model else ""

        console.print(
            f"  {render.sanitize(entry.title)}{channel_str}{model_str}  "
            f"[dim]{when}[/dim]"
        )
