"""Local cache so the same video does not go back to YouTube (rate limits)
or to the LLM.

Two folders, chosen per operating system:

- the *cache* folder holds this module's SQLite database (``YoutubeCache``):
  YouTube metadata and transcripts for videos already processed;
- the *data* folder is for persistent, user-meaningful files (reports /
  history) in a later step.

``default_cache_dir`` and ``default_data_dir`` are pure functions: the
platform string, the environment mapping and the home folder all come in as
arguments.  This module reads no environment itself — only ``config.py``
will, in a later step.

Storage problems never break a run and never print anything (stdout must
stay pure for ``-f json``): any ``sqlite3.Error`` or ``OSError`` makes a
read a miss and a write a no-op.  A file that exists but is not an SQLite
database is a miss, and the next write replaces it with a fresh database,
so a broken cache heals itself.  A ``NoTranscriptError`` raised for a valid
"no transcript" entry is *not* a storage problem: it is real information
and is propagated.

``cached_fetchers`` returns a ``fetch_metadata`` / ``fetch_transcript``
pair backed by a ``YoutubeCache``, ready to pass to ``pipeline.run``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

from . import youtube
from .models import Chapter, Transcript, TranscriptLine, Content
from .youtube import NoTranscriptError

APP_NAME = "skim-this"

#: Metadata is kept for 7 days (in seconds); transcripts are kept forever.
METADATA_MAX_AGE = 7 * 24 * 3600.0

#: The name of the YouTube cache file inside the cache folder.
YOUTUBE_FILE = "youtube.sqlite"

SCHEMA_VERSION = 1

#: Seconds to wait for other writers instead of failing (one connection
#: per operation, so the object can be shared by threads).
_BUSY_TIMEOUT = 5.0

_SCHEMA_VIDEOS = """
CREATE TABLE IF NOT EXISTS videos (
    video_id  TEXT PRIMARY KEY,
    stored_at REAL NOT NULL,
    data      TEXT NOT NULL
)"""

_SCHEMA_TRANSCRIPTS = """
CREATE TABLE IF NOT EXISTS transcripts (
    video_id  TEXT NOT NULL,
    lang      TEXT NOT NULL,
    stored_at REAL NOT NULL,
    kind      TEXT NOT NULL,
    data      TEXT NOT NULL,
    PRIMARY KEY (video_id, lang)
)"""


# ── 1. Per-OS folders ─────────────────────────────────────────────────────────


def _xdg_base(env: Mapping[str, str], name: str, home: Path, fallback: str) -> Path:
    """``$XDG_*`` value when non-empty and absolute (the XDG rule), else
    ``home / fallback``.  ``~/cache`` is not absolute and is ignored."""
    value = env.get(name, "")
    if value and Path(value).is_absolute():
        return Path(value)
    return home / fallback


def default_cache_dir(*, platform: str, env: Mapping[str, str], home: Path) -> Path:
    """Standard cache folder for this platform (never reads the environment)."""
    if platform == "darwin":
        return home / "Library" / "Caches" / APP_NAME
    if platform == "win32":
        local = env.get("LOCALAPPDATA", "")
        base = Path(local) if local else home / "AppData" / "Local"
        return base / APP_NAME / "Cache"
    return _xdg_base(env, "XDG_CACHE_HOME", home, ".cache") / APP_NAME


def default_data_dir(*, platform: str, env: Mapping[str, str], home: Path) -> Path:
    """Standard data folder for this platform (never reads the environment)."""
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    if platform == "win32":
        local = env.get("LOCALAPPDATA", "")
        base = Path(local) if local else home / "AppData" / "Local"
        return base / APP_NAME
    return _xdg_base(env, "XDG_DATA_HOME", home, ".local/share") / APP_NAME


# ── 2. The YouTube cache ──────────────────────────────────────────────────────


def _encode_video(content: Content) -> str:
    """Every field but ``caption_tracks`` (its URLs are signed and expire
    within hours) as JSON text."""
    data = {
        "url": content.url,
        "video_id": content.video_id,
        "title": content.title,
        "description": content.description,
        "channel": content.channel,
        "duration": content.duration,
        "upload_date": content.upload_date,
        "chapters": [[c.start, c.end, c.title] for c in content.chapters],
        "thumbnail_url": content.thumbnail_url,
    }
    return json.dumps(data, ensure_ascii=False)


def _decode_video(data: dict) -> Content:
    return Content(
        url=data["url"],
        video_id=data["video_id"],
        title=data["title"],
        description=data["description"],
        channel=data["channel"],
        duration=data["duration"],
        upload_date=data["upload_date"],
        thumbnail_url=data.get("thumbnail_url"),
        caption_tracks=None,
        chapters=tuple(Chapter(s, e, t) for s, e, t in data["chapters"]),
    )


def _encode_transcript(transcript: Transcript) -> str:
    data = {
        "language": transcript.language,
        "lines": [[line.start, line.text] for line in transcript.lines],
    }
    return json.dumps(data, ensure_ascii=False)


def _decode_transcript(data: dict) -> Transcript:
    return Transcript(
        language=data["language"],
        lines=[TranscriptLine(float(start), text) for start, text in data["lines"]],
    )


def _load(data_text: str) -> dict:
    data = json.loads(data_text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


class YoutubeCache:
    """SQLite cache of YouTube metadata and transcripts.

    ``path`` is the database file.  The constructor does no I/O: the parent
    folders and the file appear on the first write, and a read when the file
    does not exist is a miss that does not create it.  Each operation opens
    its own connection (open, use, close) with a few seconds of busy
    timeout, so the object can be shared by threads.  Storage problems never
    raise and never print: they are a miss (read) or a no-op (write).
    """

    def __init__(
        self,
        path: Path | str,
        *,
        clock: Callable[[], float] = time.time,
        metadata_max_age: float = METADATA_MAX_AGE,
    ) -> None:
        self.path = Path(path)
        self._clock = clock
        self._metadata_max_age = metadata_max_age

    # -- connections ----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT)

    def _read(self, query: str, params: tuple) -> object | None:
        """One row or None.  Any storage problem (missing file, broken file,
        unreadable row) is a miss, never an exception and never output."""
        try:
            if not self.path.is_file():
                return None  # a read must not create the file
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    return None  # a foreign schema is not ours: a miss
                return conn.execute(query, params).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return None

    def _open_for_write(self) -> sqlite3.Connection | None:
        """A connection with our tables ready.  None when the folder or the
        file cannot be created.  A file that is not a database is replaced
        by a fresh one; a different user_version drops the old tables."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = self._connect()
            try:
                try:
                    conn.execute("PRAGMA user_version")
                except sqlite3.DatabaseError:
                    # exists but is not an SQLite database: heal it
                    conn.close()
                    self.path.unlink()
                    conn = self._connect()
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    conn.execute("DROP TABLE IF EXISTS videos")
                    conn.execute("DROP TABLE IF EXISTS transcripts")
                conn.execute(_SCHEMA_VIDEOS)
                conn.execute(_SCHEMA_TRANSCRIPTS)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                return conn
            except BaseException:
                conn.close()
                raise
        except (sqlite3.Error, OSError):
            return None

    # -- videos (metadata) ----------------------------------------------------

    def put_video(self, content: Content) -> None:
        """Store every field of ``video`` except ``caption_tracks``.  A new
        write replaces the old row and its stored time."""
        conn = self._open_for_write()
        if conn is None:
            return
        try:
            conn.execute(
                "INSERT OR REPLACE INTO videos (video_id, stored_at, data)"
                " VALUES (?, ?, ?)",
                (content.video_id, self._clock(), _encode_video(content)),
            )
            conn.commit()
        except (sqlite3.Error, OSError):
            pass
        finally:
            conn.close()

    def get_video(self, video_id: str) -> Content | None:
        """The stored ``Content`` (same ``url``, ``caption_tracks=None``,
        ``chapters`` as a tuple of ``Chapter``), or None when missing or
        older than ``metadata_max_age``."""
        row = self._read(
            "SELECT stored_at, data FROM videos WHERE video_id = ?", (video_id,)
        )
        if row is None:
            return None
        stored_at, data_text = row
        if self._clock() - stored_at >= self._metadata_max_age:
            return None
        try:
            return _decode_video(_load(data_text))
        except (ValueError, KeyError, TypeError):
            return None  # corrupted row: a miss, not an error

    # -- transcripts ------------------------------------------------------------

    def put_transcript(self, video_id: str, lang: str | None, transcript: Transcript) -> None:
        """Store the requested language (``None`` stored as ``""``) and every
        line.  A transcript never expires."""
        conn = self._open_for_write()
        if conn is None:
            return
        try:
            conn.execute(
                "INSERT OR REPLACE INTO transcripts"
                " (video_id, lang, stored_at, kind, data)"
                " VALUES (?, ?, ?, 'transcript', ?)",
                (video_id, lang or "", self._clock(), _encode_transcript(transcript)),
            )
            conn.commit()
        except (sqlite3.Error, OSError):
            pass
        finally:
            conn.close()

    def put_no_transcript(self, video_id: str, lang: str | None) -> None:
        """Remember that this video has no transcript for that request.
        The last write for a key wins, whichever of the two kinds it was."""
        conn = self._open_for_write()
        if conn is None:
            return
        try:
            conn.execute(
                "INSERT OR REPLACE INTO transcripts"
                " (video_id, lang, stored_at, kind, data)"
                " VALUES (?, ?, ?, 'no_transcript', '{}')",
                (video_id, lang or "", self._clock()),
            )
            conn.commit()
        except (sqlite3.Error, OSError):
            pass
        finally:
            conn.close()

    def get_transcript(self, video_id: str, lang: str | None) -> Transcript | None:
        """A stored transcript, whatever its age; a still-valid "no
        transcript" entry raises ``NoTranscriptError`` (a miss afterwards);
        None when there is nothing for that ``(video_id, lang)``."""
        row = self._read(
            "SELECT stored_at, kind, data FROM transcripts"
            " WHERE video_id = ? AND lang = ?",
            (video_id, lang or ""),
        )
        if row is None:
            return None
        stored_at, kind, data_text = row
        if kind == "no_transcript":
            if self._clock() - stored_at < self._metadata_max_age:
                raise NoTranscriptError("No transcript available for this video")
            return None
        try:
            return _decode_transcript(_load(data_text))
        except (ValueError, KeyError, TypeError):
            return None  # corrupted row: a miss, not an error

    # -- maintenance -------------------------------------------------------------

    def clear(self) -> None:
        """Remove every entry.  With no file yet, it does nothing."""
        try:
            if not self.path.is_file():
                return
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version == SCHEMA_VERSION:
                    conn.execute("DELETE FROM videos")
                    conn.execute("DELETE FROM transcripts")
                else:
                    conn.execute("DROP TABLE IF EXISTS videos")
                    conn.execute("DROP TABLE IF EXISTS transcripts")
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            pass

    def counts(self) -> tuple[int, int]:
        """(video_count, transcript_count) — every row, expired or
        "no transcript" included.  ``(0, 0)`` when the file is missing,
        foreign schema, or on any storage problem (does not create the file)."""
        try:
            video_row = self._read("SELECT count(*) FROM videos", ())
            transcript_row = self._read("SELECT count(*) FROM transcripts", ())
            if video_row is None or transcript_row is None:
                return (0, 0)
            return (int(video_row[0]), int(transcript_row[0]))
        except (sqlite3.Error, OSError, TypeError):
            return (0, 0)


# ── 3. Cached fetchers ─────────────────────────────────────────────────────────


def cached_fetchers(
    cache: YoutubeCache,
    *,
    fetch_metadata: Callable[[str], Content] | None = None,
    fetch_transcript: Callable[[Content, str | None], Transcript] | None = None,
    refresh: bool = False,
    on_hit: Callable[[str], None] | None = None,
) -> tuple[Callable[[str], Content], Callable[[Content, str | None], Transcript]]:
    """Return ``(fetch_metadata, fetch_transcript)`` backed by *cache*.

    The two functions have the same signatures as
    :func:`~skim_this.youtube.fetch_metadata` and
    :func:`~skim_this.youtube.fetch_transcript`; pass the pair to
    :func:`~skim_this.pipeline.run` (its ``fetch_metadata`` /
    ``fetch_transcript`` parameters) and a video already processed is
    served from the cache instead of going back to YouTube (rate limits).

    With ``None`` for *fetch_metadata* / *fetch_transcript* the functions
    of :mod:`skim_this.youtube` are used, looked up when this function is
    called (not bound at import time).  *refresh* never reads the cache —
    it always fetches — but still stores the result.

    *on_hit* is called with ``"metadata"`` or ``"transcript"`` every time
    a value comes from the cache (a valid "no transcript" entry counts as
    a hit, just before its ``NoTranscriptError`` is re-raised); it is never
    called for a fresh fetch, and ``None`` means no callback.

    On a metadata hit the ``Content`` carries the *requested* URL (the cache
    stores the URL of the first fetch) and ``caption_tracks`` is ``None``
    (the stored URLs are signed and expire), so the yt-dlp fallback of
    :func:`~skim_this.youtube.fetch_transcript` is not available for that
    run.
    """
    if fetch_metadata is None:
        fetch_metadata = youtube.fetch_metadata
    if fetch_transcript is None:
        fetch_transcript = youtube.fetch_transcript

    def fetch(url: str) -> Content:
        video_id = youtube.parse_video_id(url)  # invalid URL: same error as today
        if not refresh:
            cached = cache.get_video(video_id)
            if cached is not None:
                if on_hit is not None:
                    on_hit("metadata")
                return replace(cached, url=url)
        content = fetch_metadata(url)
        cache.put_video(content)
        return content

    def transcript(content: Content, lang: str | None = None) -> Transcript:
        if not refresh:
            try:
                stored = cache.get_transcript(content.video_id, lang)
            except NoTranscriptError:
                if on_hit is not None:
                    on_hit("transcript")
                raise
            if stored is not None:
                if on_hit is not None:
                    on_hit("transcript")
                return stored
        try:
            result = fetch_transcript(content, lang)
        except NoTranscriptError:
            cache.put_no_transcript(content.video_id, lang)
            raise
        cache.put_transcript(content.video_id, lang, result)
        return result

    return fetch, transcript
