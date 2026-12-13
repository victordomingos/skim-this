"""The report history (SQLite): what the library has already produced, so
the same request does not go to the LLM a second time and a future GUI can
list and reopen past reports.

Reports are *user data*, not a cache: the history lives in the data folder
(``config.data_dir()`` / ``SKIM_DATA_DIR``) and its entries never expire
(the YouTube cache in :mod:`skim_this.cache` is what expires).  Both stores
share one database (``storage.STORE_FILE``) and one ``SCHEMA_VERSION``;
``HISTORY_FILE`` keeps the name of the legacy ``history.sqlite`` that
``storage.ensure_migrated`` reads from.

The public parts:

- ``report_to_data`` / ``report_from_data``: the complete, JSON-safe round
  trip of a :class:`~skim_this.models.Report` — every field of ``Content`` but
  ``caption_tracks`` (its URLs are signed and expire), the transcript with
  its lines, summary, key points, questions, analysis and chapter
  summaries; ``None`` and empty containers stay distinct.
- ``history_key``: a stable text key for "the same request" — the same
  inputs give the same key in every process (a SHA-256 of a canonical
  JSON; the built-in ``hash`` is not stable between runs).
- ``HistoryEntry``: the metadata of one stored report (enough for a GUI
  list, no body).
- ``ReportHistory``: the store.

Storage rules (the same as :class:`~skim_this.cache.YoutubeCache`): the
constructor does no I/O — the folder and the file appear on the first
write, and a read when the file does not exist is a miss that does not
create it.  Each operation opens its own connection (open, use, close)
with a few seconds of busy timeout, so the object can be shared by
threads.  Storage problems never break a run and never write to the
terminal (stdout must stay pure for ``-f json``): any ``sqlite3.Error`` or
``OSError`` makes a read a miss and a write a no-op.  A file that exists
but is not an SQLite database is replaced by a fresh one on the next
write, and a different ``PRAGMA user_version`` drops the old table.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .digest import valid_digest
from .models import (
    Chapter,
    ChapterSummary,
    Report,
    Transcript,
    TranscriptLine,
    Content,
)
from .storage import (
    SCHEMA_REPORTS as _SCHEMA_REPORTS,
    SCHEMA_VERSION,
)

#: The name of the legacy report-history file (the migration source only;
#: the table now lives in ``storage.STORE_FILE`` in the data folder).
HISTORY_FILE = "history.sqlite"

#: Seconds to wait for other writers instead of failing (one connection
#: per operation, so the object can be shared by threads).
_BUSY_TIMEOUT = 5.0


# ── 1. The report as data ─────────────────────────────────────────────────────


def _content_to_data(content: Content) -> dict:
    """Every field but ``caption_tracks`` (its URLs are signed and expire
    within hours) as a JSON-able dict."""
    return {
        "url": content.url,
        "video_id": content.video_id,
        "title": content.title,
        "description": content.description,
        "channel": content.channel,
        "duration": content.duration,
        "upload_date": content.upload_date,
        "thumbnail_url": content.thumbnail_url,
        "translated_title": content.translated_title,
        "chapters": [[c.start, c.end, c.title] for c in content.chapters],
    }


def _content_from_data(data: dict) -> Content:
    return Content(
        url=data["url"],
        video_id=data["video_id"],
        title=data["title"],
        description=data["description"],
        channel=data["channel"],
        duration=data["duration"],
        upload_date=data["upload_date"],
        thumbnail_url=data.get("thumbnail_url"),
        translated_title=data.get("translated_title"),
        caption_tracks=None,
        chapters=tuple(Chapter(s, e, t) for s, e, t in data["chapters"]),
    )


def _transcript_to_data(transcript: Transcript) -> dict:
    return {
        "language": transcript.language,
        "lines": [[line.start, line.text] for line in transcript.lines],
    }


def _transcript_from_data(data: dict) -> Transcript:
    return Transcript(
        language=data["language"],
        lines=[TranscriptLine(float(start), text) for start, text in data["lines"]],
    )


def _chapters_to_data(chapters: list[ChapterSummary]) -> list[dict]:
    return [
        {
            "start": c.start,
            "end": c.end,
            "title": c.title,
            "summary": c.summary,
            "source": c.source,
            "translated_title": c.translated_title,
        }
        for c in chapters
    ]


def _chapters_from_data(data: list[dict]) -> list[ChapterSummary]:
    return [
        ChapterSummary(c["start"], c["end"], c["title"], c["summary"], c["source"],
                       c.get("translated_title"))  # old reports lack the field (6d)
        for c in data
    ]


def report_to_data(report: Report) -> dict:
    """A complete, JSON-safe dict of *report*.

    Every field of ``Content`` except ``caption_tracks``, the transcript with
    its language and lines, and the summary, key points, questions, analysis
    and chapter summaries.  ``None`` and empty (``[]``, ``{}``) stay
    distinct.  Not :meth:`Report.to_dict`: that is the output format and
    drops the transcript lines.
    """
    return {
        "content": _content_to_data(report.content),
        "transcript": None if report.transcript is None else _transcript_to_data(report.transcript),
        "summary": report.summary,
        "keypoints": report.keypoints,
        "questions": report.questions,
        "analysis": report.analysis,
        "chapters": None if report.chapters is None else _chapters_to_data(report.chapters),
        "conversation_history": report.conversation_history,
        "chat_digest": report.chat_digest,
        "translation": None if report.translation is None else _transcript_to_data(report.translation),
        "description_translation": report.description_translation,
    }


def report_from_data(data: dict) -> Report:
    """The :class:`~skim_this.models.Report` behind a dict made by
    :func:`report_to_data` (or ``json.loads`` of its ``json.dumps``):
    ``caption_tracks`` comes back as ``None``, ``chapters`` as a tuple of
    :class:`~skim_this.models.Chapter`, the transcript lines' starts as
    floats, and ``None`` apart from empty containers.

    Backward-compatible with reports saved before ``content`` replaced
    ``video``: if ``data["content"]`` is absent, the function falls back
    to ``data.get("video")`` so that reports saved by earlier versions are
    loaded without error.
    """
    transcript = None if data["transcript"] is None else _transcript_from_data(data["transcript"])
    chapters = None if data["chapters"] is None else _chapters_from_data(data["chapters"])
    return Report(
        content=_content_from_data(data.get("content") or data.get("video")),
        transcript=transcript,
        summary=data["summary"],
        keypoints=data["keypoints"],
        questions=data["questions"],
        analysis=data["analysis"],
        chapters=chapters,
        conversation_history=data.get("conversation_history"),
        chat_digest=data.get("chat_digest"),
        translation=None if data.get("translation") is None
        else _transcript_from_data(data["translation"]),
        description_translation=data.get("description_translation"),
    )


# ── 2. The key for "the same request" ─────────────────────────────────────────


def _as_str(value: str | None) -> str:
    """``None`` and ``""`` are the same request."""
    return value or ""


def _as_sorted(value: Sequence[str] | None) -> list[str]:
    """``None`` and empty are the same, and the order does not matter."""
    return sorted(value or ())


def _as_list(value: Sequence[str] | None) -> list[str]:
    """``None`` and empty are the same, a tuple and a list too; the order
    does matter (a tuple is normalised to a list so the JSON is equal)."""
    return list(value or ())


def history_key(
    *,
    video_id: str = "",
    source_kind: str = "youtube",
    canonical_value: str | bytes | None = None,
    provider: str | None,
    model: str | None,
    lang: str | None,
    output_language: str | None,
    sections: Sequence[str] | None,
    size: str,
    max_chars: int | None,
    questions: Sequence[str] | None,
    analysis_dimensions: Sequence[str] | None,
    think: bool = False,
    max_tokens: int | None = None,
) -> str:
    """A stable text key for "the same request": the same inputs give the
    same key in every process (a SHA-256 of a canonical JSON — the built-in
    ``hash`` is randomised between runs).

    The key format is ``{kind}:{sha256_hash}`` where *kind* is the source
    kind (e.g. ``"youtube"``, ``"text"``, ``"file"``, ``"webpage"``).
    This makes stored-report keys human-readable in ``skim history`` output
    without any lookup.

    Normalised first: ``provider``, ``model`` and ``lang`` — ``None`` and
    ``""`` are the same; ``questions`` — ``None`` and empty are the same and
    the order matters; ``sections`` and ``analysis_dimensions`` — the order
    does not matter and ``None`` and empty are the same.  Everything else
    as given (``max_chars=None`` and ``max_chars=0`` differ).  ``think`` is
    part of the key only when ``True``, so a request without it keys the
    same as before 30c (stored reports keep matching).  ``max_tokens`` is
    part of the key only when set (``None`` keys as before, so stored
    reports keep matching).

    *video_id* is the YouTube video identifier (defaults to empty string,
    kept for backward compatibility).  *canonical_value*, when provided, is
    the source-specific canonical that replaces *video_id* in the hash
    payload:

    - ``"youtube"`` → the video id (default behavior)
    - ``"webpage"`` → the URL with scheme+host lowercased, path/query as-is
    - ``"text"`` → UTF-8 bytes of the text (title/file_name excluded)
    - ``"file"`` → the file's content bytes (path excluded)

    The *source_kind* parameter selects the prefix (defaults to
    ``"youtube"``); callers that pass *canonical_value* should also set the
    matching kind.
    """
    # Use canonical_value for non-YouTube sources; fall back to video_id
    # for backward compatibility (YouTube path still works).
    if canonical_value is not None:
        if isinstance(canonical_value, bytes):
            canon_text = canonical_value.decode("utf-8", errors="replace")
        else:
            canon_text = canonical_value
    else:
        canon_text = video_id

    payload = {
        "video_id": canon_text,
        "provider": _as_str(provider),
        "model": _as_str(model),
        "lang": _as_str(lang),
        "output_language": output_language,
        "sections": _as_sorted(sections),
        "size": size,
        "max_chars": max_chars,
        "questions": _as_list(questions),
        "analysis_dimensions": _as_sorted(analysis_dimensions),
    }
    if think:
        payload["think"] = True
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    hash_value = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{source_kind}:{hash_value}"


# ── 3. The store ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class HistoryEntry:
    """One row of the history: the metadata of a stored report (enough for a
    GUI list), without its body."""

    key: str
    video_id: str
    title: str
    channel: str
    created_at: float
    provider: str | None
    model: str | None
    sections: tuple[str, ...]
    url: str | None = None
    lang: str | None = None
    size: str | None = None
    questions: tuple[str, ...] = ()
    refresh: bool = False
    think: bool = False
    output_language: str = "English"
    source: str = "report"

    # Fields below are optional and may be absent for non-report entries
    # (e.g. chat sessions).
    data: dict | None = None  # raw data JSON (for _user_title, source_kind)


def generate_chat_key(conversation: list[dict[str, str]]) -> str:
    """Generate a stable ``chat:<sha256>`` key from a chat conversation.

    The hash is computed over the full conversation (all Q&A pairs), so the
    same conversation always produces the same key.  This enables deduplication
    when the user saves the same chat twice.
    """
    canonical = json.dumps(conversation, sort_keys=True, ensure_ascii=False)
    hash_value = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"chat:{hash_value}"


def _generate_chat_title(
    conversation: list[dict[str, str]],
    *,
    env: dict[str, str] | None = None,
) -> str:
    """Generate a short title for a chat session using the LLM.

    Sends the first 3 user questions to the LLM and asks for a concise
    summary (max ~80 chars).  Falls back to a truncated first question
    when the LLM is unavailable.
    """
    # Gather up to 3 user questions.
    user_questions: list[str] = []
    for msg in conversation:
        if msg.get("role") == "user":
            user_questions.append(msg.get("text", ""))
        if len(user_questions) >= 3:
            break

    if not user_questions:
        return "Chat"

    # Build a compact prompt with the questions.
    q_text = "\n".join(f"Q{i + 1}: {q}" for i, q in enumerate(user_questions))
    prompt = (
        "Summarize the following questions in a short title (max 80 "
        "characters, no trailing period).  Return only the title, nothing else.\n\n"
        f"{q_text}"
    )

    # Try the LLM (same path as the CLI: reads LLM_* env vars).
    try:
        from skim_this.llm.selection import resolve_model

        resolved = resolve_model(None, None, env=env or {})
        from skim_this.llm import make_llm as _make_llm

        llm = _make_llm(resolved, env=env)
        try:
            answer, _ = llm.chat(
                [{"role": "user", "content": prompt}],
                max_tokens=80,
                temperature=0.3,
            )
            title = answer.strip()
            if title:
                return title[:80]
        finally:
            llm.close()
    except Exception:  # pylint: disable=broad-exception-caught
        pass  # LLM unavailable — fall through to fallback

    # Fallback: truncate the first question.
    first = user_questions[0].strip()
    return first[:80] if first else "Chat"


class ReportHistory:
    """SQLite history of the reports this library has produced.

    ``path`` is the database file (``storage.STORE_FILE`` inside the data
    folder in practice).  The constructor does no I/O: the parent folders and the
    file appear on the first write, and a read when the file does not exist
    is a miss that does not create it.  Each operation opens its own
    connection (open, use, close) with a few seconds of busy timeout, so the
    object can be shared by threads.  Storage problems never raise and never
    print: they are a miss (read) or a no-op (write).  Reports never
    expire.  ``entry(key)`` is the single-entry read: the entry for one key
    (the same object ``entries()`` would list), or ``None`` on a miss or
    storage problem.
    """

    def __init__(
        self,
        path: Path | str,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self._clock = clock

    # -- connections ----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT)

    def _read(self, query: str, params: tuple) -> object | None:
        """One row or None.  Any storage problem (missing file, broken file,
        foreign schema) is a miss, never an exception and never output."""
        try:
            if not self.path.is_file():
                return None  # a read must not create the file
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    # Migrate version 1 → 2 (adds columns).  For other versions
                    # leave the file alone and treat it as a miss.
                    if version == 1:
                        try:
                            for col_type in (
                                ("url", "TEXT"),
                                ("lang", "TEXT"),
                                ("size", "TEXT"),
                                ("questions", "TEXT"),
                                ("refresh", "INTEGER NOT NULL DEFAULT 0"),
                                ("think", "INTEGER NOT NULL DEFAULT 0"),
                                ("output_language", "TEXT NOT NULL DEFAULT 'English'"),
                            ):
                                try:
                                    conn.execute(f"ALTER TABLE reports ADD COLUMN {col_type[0]} {col_type[1]}")
                                except sqlite3.OperationalError:
                                    pass  # column already exists (foreign schema)
                            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                            conn.commit()
                        except sqlite3.OperationalError:
                            return None  # foreign schema: a miss
                    elif version == 2:
                        try:
                            conn.execute("ALTER TABLE reports ADD COLUMN conversation_history TEXT")
                        except sqlite3.OperationalError:
                            pass  # column already exists (foreign schema)
                    elif version == 3:
                        try:
                            conn.execute("ALTER TABLE reports ADD COLUMN source TEXT NOT NULL DEFAULT 'report'")
                            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                            conn.commit()
                        except sqlite3.OperationalError:
                            pass  # column already exists (foreign schema)
                return conn.execute(query, params).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return None

    def _read_all(self, query: str, params: tuple) -> list[tuple]:
        """All the rows, or [] on any storage problem (missing file, broken
        file, foreign schema)."""
        try:
            if not self.path.is_file():
                return []  # a read must not create the file
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    if version == 1:
                        try:
                            for col_type in (
                                ("url", "TEXT"),
                                ("lang", "TEXT"),
                                ("size", "TEXT"),
                                ("questions", "TEXT"),
                                ("refresh", "INTEGER NOT NULL DEFAULT 0"),
                                ("think", "INTEGER NOT NULL DEFAULT 0"),
                                ("output_language", "TEXT NOT NULL DEFAULT 'English'"),
                            ):
                                try:
                                    conn.execute(f"ALTER TABLE reports ADD COLUMN {col_type[0]} {col_type[1]}")
                                except sqlite3.OperationalError:
                                    pass  # column already exists (foreign schema)
                            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                            conn.commit()
                        except sqlite3.OperationalError:
                            return []  # foreign schema: skip
                    elif version == 2:
                        try:
                            conn.execute("ALTER TABLE reports ADD COLUMN conversation_history TEXT")
                        except sqlite3.OperationalError:
                            pass  # column already exists (foreign schema)
                    elif version == 3:
                        try:
                            conn.execute("ALTER TABLE reports ADD COLUMN source TEXT NOT NULL DEFAULT 'report'")
                            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                            conn.commit()
                        except sqlite3.OperationalError:
                            pass  # column already exists (foreign schema)
                return conn.execute(query, params).fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return []

    def _open_for_write(self) -> sqlite3.Connection | None:
        """A connection with our tables ready.  None when the folder or the
        file cannot be created.  A file that is not an SQLite database is
        replaced by a fresh one; a different user_version migrates the
        existing table, adding missing columns with defaults."""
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
                    # Migrate: add missing columns from version 1 → 2.
                    # For other (foreign) versions, drop the table and start fresh.
                    if version == 1:
                        for col_type in (
                            ("url", "TEXT"),
                            ("lang", "TEXT"),
                            ("size", "TEXT"),
                            ("questions", "TEXT"),
                            ("refresh", "INTEGER NOT NULL DEFAULT 0"),
                            ("think", "INTEGER NOT NULL DEFAULT 0"),
                            ("output_language", "TEXT NOT NULL DEFAULT 'English'"),
                        ):
                            try:
                                conn.execute(f"ALTER TABLE reports ADD COLUMN {col_type[0]} {col_type[1]}")
                            except sqlite3.OperationalError:
                                pass  # column already exists
                    elif version == 2:
                        try:
                            conn.execute("ALTER TABLE reports ADD COLUMN conversation_history TEXT")
                        except sqlite3.OperationalError:
                            pass  # column already exists (foreign schema)
                    conn.execute("DROP TABLE IF EXISTS reports")
                conn.execute(_SCHEMA_REPORTS)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                return conn
            except BaseException:
                conn.close()
                raise
        except (sqlite3.Error, OSError):
            return None

    def _load(self, data_text: str) -> dict:
        data = json.loads(data_text)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return data

    # -- the API ---------------------------------------------------------------

    def put(
        self,
        key: str,
        report: Report,
        *,
        provider: str | None,
        model: str | None,
        sections: Sequence[str] | None,
        url: str | None = None,
        lang: str | None = None,
        size: str | None = None,
        questions: Sequence[str] | None = None,
        refresh: bool = False,
        think: bool = False,
        output_language: str = "English",
        source: str = "report",
    ) -> None:
        """Store *report* (with :func:`report_to_data`) under *key*, with its
        entry fields (``video_id``, ``title``, ``channel`` from
        ``report.content``; ``created_at = clock()``).  Replaces any row with
        that key.  A storage problem is a no-op, never an error.
        
        *source* defaults to ``"report"``; pass ``"chat"`` for chat sessions."""
        conn = self._open_for_write()
        if conn is None:
            return
        try:
            conn.execute(
                "INSERT OR REPLACE INTO reports"
                " (key, video_id, title, channel, created_at, provider,"
                " model, sections, url, lang, size, questions,"
                " refresh, think, output_language, data, conversation_history, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    report.content.video_id,
                    report.content.title,
                    report.content.channel,
                    self._clock(),
                    provider,
                    model,
                    json.dumps(list(sections or ()), ensure_ascii=False),
                    url,
                    lang,
                    size,
                    json.dumps(list(questions or ()), ensure_ascii=False),
                    1 if refresh else 0,
                    1 if think else 0,
                    output_language,
                    json.dumps(report_to_data(report), ensure_ascii=False),
                    json.dumps(report.conversation_history, ensure_ascii=False) if report.conversation_history else None,
                    source,
                ),
            )
            conn.commit()
        except (sqlite3.Error, OSError):
            pass
        finally:
            conn.close()

    def save_chat(
        self,
        conversation: list[dict[str, str]],
        title: str,
        *,
        model: str | None = None,
        provider: str | None = None,
        key: str | None = None,
        digest: dict | None = None,
    ) -> str | None:
        """Save a free-form chat session to the history.

        *conversation* is a list of ``{"role": "user"|"assistant", "text": ...}``
        dicts.  *title* is the display title (generated by the caller, typically
        via :func:`_generate_chat_title`).  The method generates a stable
        ``chat:<sha256>`` key from the conversation content — or takes *key*
        (a session key the caller holds stable across the session's questions,
        2026-12-12: the conversation is saved at every change, so the entry
        must update in place instead of spawning one row per question) —
        stores the conversation in the ``conversation_history`` column, and
        writes the chat metadata (title, model, provider, source_kind) into
        the ``data`` JSON column.  Returns the key on success, ``None`` on
        storage failure.

        *digest* (Área 33, Fase D) is the rolling summary of the conversation
        the chat drops — ``{"text": str, "covered": int}```, stored in the
        ``data`` JSON and never rendered.  ``None`` keeps the row's existing
        digest (the save-at-send must not wipe it before the post-answer
        save refreshes it); a new session key starts clean.

        If an entry with the same key already exists, its row is replaced:
        its ``created_at`` stays (the session was created then), and its
        title survives — a user rename wins, otherwise the stored title is
        kept and *title* only seeds a session's first save.
        """
        key = key or generate_chat_key(conversation)
        conn = self._open_for_write()
        if conn is None:
            return None
        try:
            # An existing row: keep its created_at and its effective title
            # (a user rename wins; otherwise the stored title stays stable
            # across the session's saves).
            existing = self._read(
                "SELECT data, created_at FROM reports WHERE key = ?", (key,))
            user_title = None
            stored_title = None
            created_at = None
            existing_digest = None
            if existing and isinstance(existing[0], str):
                created_at = existing[1]
                try:
                    existing_data = json.loads(existing[0])
                    if isinstance(existing_data, dict):
                        if existing_data.get("_user_title"):
                            user_title = existing_data["_user_title"]
                        stored = existing_data.get("title")
                        if isinstance(stored, str) and stored.strip():
                            stored_title = stored.strip()
                        existing_digest = valid_digest(existing_data.get("digest"))
                except (ValueError, TypeError):
                    pass

            effective_title = (user_title or stored_title
                               or (title.strip() or "Chat"))
            ts = created_at if created_at is not None else self._clock()

            chat_data = {
                "source_kind": "chat",
                "title": effective_title,
                "model": model,
                "provider": provider,
            }
            carried = valid_digest(digest) if digest is not None else existing_digest
            if carried is not None:
                chat_data["digest"] = carried
            conn.execute(
                "INSERT OR REPLACE INTO reports"
                " (key, video_id, title, channel, created_at, provider,"
                " model, sections, url, lang, size, questions,"
                " refresh, think, output_language, data, conversation_history, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    "",  # video_id: not applicable for chat
                    effective_title,
                    "",  # channel: not applicable for chat
                    ts,
                    provider,
                    model,
                    json.dumps([], ensure_ascii=False),  # sections: empty
                    None,  # url
                    None,  # lang
                    None,  # size
                    json.dumps([], ensure_ascii=False),  # questions: empty
                    0,  # refresh
                    0,  # think
                    "English",  # output_language
                    json.dumps(chat_data, ensure_ascii=False),
                    json.dumps(conversation, ensure_ascii=False),
                    "chat",  # source
                ),
            )
            conn.commit()
            return key
        except (sqlite3.Error, OSError):
            return None
        finally:
            conn.close()

    def get(self, key: str) -> Report | None:
        """The stored report, whatever its age (reports never expire); None
        when missing, from a foreign schema, or its row cannot be read
        back."""
        row = self._read("SELECT data FROM reports WHERE key = ?", (key,))
        if row is None:
            return None
        data_text = row[0]
        try:
            return report_from_data(self._load(data_text))
        except (ValueError, KeyError, TypeError):
            return None  # corrupted row: a miss, not an error

    def conversation(self, key: str) -> list[dict] | None:
        """The stored conversation of a ``chat:`` *key* (the
        ``conversation_history`` column: ``[{"role", "text"}, …]``), or
        ``None`` when the row is missing, empty or cannot be read back."""
        row = self._read("SELECT conversation_history FROM reports WHERE key = ?", (key,))
        if row is None or not row[0]:
            return None
        try:
            value = json.loads(row[0])
        except ValueError:
            return None  # corrupted row: a miss, not an error
        return value if isinstance(value, list) else None

    def chat_digest(self, key: str) -> dict | None:
        """The rolling digest stored for a chat session row (Área 33,
        Fase D): ``{"text": str, "covered": int}`` from the ``data``
        JSON, or ``None`` (missing row, no digest, corrupt data)."""
        row = self._read("SELECT data FROM reports WHERE key = ?", (key,))
        if row is None or not row[0]:
            return None
        try:
            data = json.loads(row[0])
        except ValueError:
            return None
        if isinstance(data, dict):
            return valid_digest(data.get("digest"))
        return None

    def entry(self, key: str) -> HistoryEntry | None:
        """The entry for one *key* (the same object :meth:`entries` would
        list), or ``None`` when there is no such row, from a foreign
        schema, or on any storage problem (including a missing file, which
        is not created)."""
        row = self._read(
            "SELECT key, video_id, title, channel, created_at, provider,"
            " model, sections, url, lang, size, questions, refresh, think,"
            " output_language, data FROM reports WHERE key = ?",
            (key,),
        )
        if row is None:
            return None
        try:
            data_text = row[15] if len(row) > 15 else None
            data_dict = None
            if data_text:
                try:
                    data_dict = json.loads(data_text)
                    if not isinstance(data_dict, dict):
                        data_dict = None
                except (ValueError, TypeError):
                    data_dict = None
            return HistoryEntry(
                key=row[0],
                video_id=row[1] or "",
                title=row[2],
                channel=row[3] or "",
                created_at=float(row[4]),
                provider=row[5],
                model=row[6],
                sections=tuple(json.loads(row[7])),
                url=row[8],
                lang=row[9],
                size=row[10],
                questions=tuple(json.loads(row[11])) if row[11] else (),
                refresh=bool(row[12]),
                think=bool(row[13]),
                output_language=row[14],
                data=data_dict,
            )
        except (ValueError, KeyError, TypeError):
            return None  # corrupted row: a miss, not an error

    def entries(self, limit: int | None = None) -> list[HistoryEntry]:
        """The stored reports, newest first (``created_at``, then the latest
        write); at most *limit* of them.  Rows that cannot be read back are
        skipped; any storage problem gives ``[]``."""
        query = (
            "SELECT key, video_id, title, channel, created_at, provider,"
            " model, sections, url, lang, size, questions, refresh, think,"
            " output_language, data, seq FROM reports"
            " ORDER BY created_at DESC, seq DESC"
        )
        params: tuple = ()
        if limit is not None:
            query += " LIMIT ?"
            params = (limit,)
        result: list[HistoryEntry] = []
        for row in self._read_all(query, params):
            try:
                data_text = row[15] if len(row) > 15 else None
                data_dict = None
                if data_text:
                    try:
                        data_dict = json.loads(data_text)
                        if not isinstance(data_dict, dict):
                            data_dict = None
                    except (ValueError, TypeError):
                        data_dict = None
                result.append(
                    HistoryEntry(
                        key=row[0],
                        video_id=row[1] or "",
                        title=row[2],
                        channel=row[3] or "",
                        created_at=float(row[4]),
                        provider=row[5],
                        model=row[6],
                        sections=tuple(json.loads(row[7])),
                        url=row[8],
                        lang=row[9],
                        size=row[10],
                        questions=tuple(json.loads(row[11])) if row[11] else (),
                        refresh=bool(row[12]),
                        think=bool(row[13]),
                        output_language=row[14],
                        data=data_dict,
                    )
                )
            except (ValueError, KeyError, TypeError):
                continue  # corrupted row: a miss for that entry
        return result

    def delete(self, key: str) -> None:
        """Remove one entry.  With no file yet, it does nothing."""
        try:
            if not self.path.is_file():
                return
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version == SCHEMA_VERSION:
                    conn.execute("DELETE FROM reports WHERE key = ?", (key,))
                else:
                    conn.execute("DROP TABLE IF EXISTS reports")
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            pass

    def clear(self) -> None:
        """Remove every entry.  With no file yet, it does nothing."""
        try:
            if not self.path.is_file():
                return
            conn = self._connect()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version == SCHEMA_VERSION:
                    conn.execute("DELETE FROM reports")
                else:
                    conn.execute("DROP TABLE IF EXISTS reports")
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            pass

    def count(self) -> int:
        """Stored report count.  ``0`` when the file is missing,
        foreign schema, or on any storage problem (does not create the file)."""
        try:
            row = self._read("SELECT count(*) FROM reports", ())
            if row is None:
                return 0
            return int(row[0])
        except (sqlite3.Error, OSError, TypeError):
            return 0
