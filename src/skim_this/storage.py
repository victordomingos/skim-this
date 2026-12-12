"""``skim_this.storage``: the one SQLite database behind the CLI and the GUI.

One file — ``skim-this.sqlite`` in the data folder (:func:`~skim_this.config.data_dir`,
``SKIM_DATA_DIR``) — holds everything that used to live in three places:
the web page's settings (``web-settings.json``), the report history and
chats (``history.sqlite``) and the YouTube cache (``youtube.sqlite`` in the
cache folder).

``SCHEMA_VERSION`` is shared by :class:`~skim_this.cache.YoutubeCache` and
:class:`~skim_this.history.ReportHistory`: both check the same ``PRAGMA
user_version`` against the same file, so the two stores coexist in one
database (and a different version is still "not ours" — each store heals
its own tables on write, as before).

:func:`ensure_migrated` is the one-time move of the legacy files into the
new database: it copies the rows (columns present in both) out of
``youtube.sqlite`` and ``history.sqlite`` and the settings JSON text out of
``web-settings.json``, and renames each legacy file to
``<name>.pre-merge.bak`` only after a successful copy.  It is idempotent,
and a storage problem never breaks a run (the stores' rule: a failure is
silent).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

__all__ = (
    "STORE_FILE",
    "SCHEMA_VERSION",
    "SCHEMA_VIDEOS",
    "SCHEMA_TRANSCRIPTS",
    "SCHEMA_REPORTS",
    "SCHEMA_SETTINGS",
    "ensure_migrated",
)

#: The name of the one database file inside the data folder.
STORE_FILE = "skim-this.sqlite"

#: The schema version of the one database, shared by both stores.
SCHEMA_VERSION = 5

#: Seconds to wait for other writers instead of failing.
_BUSY_TIMEOUT = 5.0

#: Seconds the settings row's value is stored as text (compact JSON).
_SETTINGS_KEY = "web"

#: The legacy files this module migrates from, by role.
_LEGACY_YOUTUBE = "youtube.sqlite"
_LEGACY_HISTORY = "history.sqlite"
_LEGACY_SETTINGS = "web-settings.json"

#: The suffix a migrated legacy file gets.
_BAK = ".pre-merge.bak"

# ── the DDL: the single source of the four tables ─────────────────────────────

SCHEMA_VIDEOS = """
CREATE TABLE IF NOT EXISTS videos (
    video_id  TEXT PRIMARY KEY,
    stored_at REAL NOT NULL,
    data      TEXT NOT NULL
)"""

SCHEMA_TRANSCRIPTS = """
CREATE TABLE IF NOT EXISTS transcripts (
    video_id  TEXT NOT NULL,
    lang      TEXT NOT NULL,
    stored_at REAL NOT NULL,
    kind      TEXT NOT NULL,
    data      TEXT NOT NULL,
    PRIMARY KEY (video_id, lang)
)"""

SCHEMA_REPORTS = """
CREATE TABLE IF NOT EXISTS reports (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    video_id    TEXT NOT NULL,
    title       TEXT NOT NULL,
    channel     TEXT NOT NULL,
    created_at  REAL NOT NULL,
    provider    TEXT,
    model       TEXT,
    sections    TEXT NOT NULL,
    url         TEXT,
    lang        TEXT,
    size        TEXT,
    questions   TEXT,
    refresh     INTEGER NOT NULL DEFAULT 0,
    think       INTEGER NOT NULL DEFAULT 0,
    output_language TEXT NOT NULL DEFAULT 'English',
    data            TEXT NOT NULL,
    conversation_history TEXT,
    source      TEXT NOT NULL DEFAULT 'report'
)"""

SCHEMA_SETTINGS = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
)"""

_ALL_DDL = (SCHEMA_VIDEOS, SCHEMA_TRANSCRIPTS, SCHEMA_REPORTS, SCHEMA_SETTINGS)


# ── the migration ──────────────────────────────────────────────────────────────


def ensure_migrated(data_dir: str | Path, cache_dir: str | Path | None = None) -> None:
    """Make the one database ready, moving the legacy files into it once.

    Parameters
    ----------
    data_dir : str or Path
        The data folder: the database (``skim-this.sqlite``) lives there,
        and the legacy ``history.sqlite`` and ``web-settings.json`` are
        looked up there.
    cache_dir : str or Path, optional
        The cache folder: the legacy ``youtube.sqlite`` is looked up there
        (this is the only remaining use of ``SKIM_CACHE_DIR``).

    Idempotent and silent: after the first call the legacy files are gone
    (renamed to ``<name>.pre-merge.bak``), so later calls only check the
    database.  A problem with any legacy file leaves that file untouched
    and never raises — storage failures never break a run.

    When there is nothing to move and no database yet, it does nothing:
    the folders and files stay untouched and the first real writer creates
    the database (so ``--no-cache`` or a failed run create no file).
    """
    try:
        base = Path(data_dir)
        db = base / STORE_FILE
        legacy = [base / _LEGACY_HISTORY, base / _LEGACY_SETTINGS]
        if cache_dir is not None:
            legacy.append(Path(cache_dir) / _LEGACY_YOUTUBE)
        if not db.exists() and not any(path.is_file() for path in legacy):
            return
        base.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db, timeout=_BUSY_TIMEOUT)
        try:
            for ddl in _ALL_DDL:
                conn.execute(ddl)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        finally:
            conn.close()
        if cache_dir is not None:
            _quiet(_migrate_database, Path(cache_dir) / _LEGACY_YOUTUBE, db,
                    ("videos", "transcripts"))
        _quiet(_migrate_database, base / _LEGACY_HISTORY, db, ("reports",))
        _quiet(_migrate_settings, base / _LEGACY_SETTINGS, db)
    except (sqlite3.Error, OSError, ValueError):
        pass  # storage problems never break a run


def _quiet(fn, *args) -> None:
    """Run one migration step; a failure leaves that legacy file alone."""
    try:
        fn(*args)
    except (sqlite3.Error, OSError, ValueError):
        pass


def _migrate_database(legacy: Path, db: Path, tables: tuple[str, ...]) -> None:
    """Copy the rows of *legacy*'s tables into *db*, then rename *legacy*
    aside.  A missing or unreadable legacy file is left alone (nothing is
    renamed); the rename happens only after a successful copy."""
    if not legacy.is_file():
        return
    src = sqlite3.connect(f"{legacy.as_uri()}?mode=ro", uri=True,
                          timeout=_BUSY_TIMEOUT)
    try:
        dst = sqlite3.connect(db, timeout=_BUSY_TIMEOUT)
        try:
            for table in tables:
                _copy_table(src, dst, table)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    legacy.replace(legacy.with_name(legacy.name + _BAK))


def _copy_table(src: sqlite3.Connection, dst: sqlite3.Connection,
                table: str) -> None:
    """Copy the rows of *table* from *src* into *dst*, keeping the columns
    both have (the legacy file may lack columns the new schema added)."""
    src_cols = [row[1] for row in src.execute(f"PRAGMA table_info({table})")]
    if not src_cols:
        return  # the table is not in the legacy file
    dst_cols = {row[1] for row in dst.execute(f"PRAGMA table_info({table})")}
    cols = [c for c in src_cols if c in dst_cols]
    if not cols:
        return
    col_list = ", ".join(f"[{c}]" for c in cols)
    placeholders = ", ".join("?" for _ in cols)
    rows = src.execute(f"SELECT {col_list} FROM [{table}]").fetchall()
    if rows:
        dst.executemany(
            f"INSERT OR IGNORE INTO [{table}] ({col_list}) "
            f"VALUES ({placeholders})",
            rows,
        )


def _migrate_settings(legacy: Path, db: Path) -> None:
    """Move the settings JSON text from *legacy* into the ``settings``
    table (row ``web``), then rename *legacy* aside."""
    if not legacy.is_file():
        return
    try:
        text = legacy.read_text(encoding="utf-8")
    except OSError:
        return
    conn = sqlite3.connect(db, timeout=_BUSY_TIMEOUT)
    try:
        conn.execute(SCHEMA_SETTINGS)
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (_SETTINGS_KEY, text),
        )
        conn.commit()
    finally:
        conn.close()
    legacy.replace(legacy.with_name(legacy.name + _BAK))