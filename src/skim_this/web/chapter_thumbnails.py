"""32e — ``skim_this.web.chapter_thumbnails``: generate chapter thumbnails from
cached YouTube videos and enforce cache limits (7 days, 100 MB by default).

Key functions:

- ``thumbnail_path(video_id, timestamp, cache_dir)`` — canonical path for a
  thumbnail image.  Returns ``None`` when *cache_dir* is empty/missing.

- ``generate_thumbnail(video_id, timestamp, cache_dir)`` — runs ``ffmpeg`` on
  the cached video (``videos/{video_id}.{webm,mp4, …}``) and writes a single
  JPEG frame.  Returns the path on success, ``None`` on failure.

- ``ThumbnailCache(cache_dir, max_age, max_size)`` — manages the thumbnail
  cache:

  - ``prune()`` — removes files older than ``max_age`` until total size is
    under ``max_size`` bytes.  Updates limits on every call.

  - ``size()`` — current cache size in bytes.

  - ``update_settings(max_age, max_size)`` — change the limits for the next
    prune.

The cache stores thumbnails in ``<cache_dir>/thumbnails/<video_id>/<timestamp>.jpg``.
Each timestamp is the chapter start time in seconds (whole seconds).

``start_background_pruner(cache, interval=300)`` starts a daemon thread that
calls ``cache.prune()`` every *interval* seconds (default 5 minutes).

All cache operations are silent: failures never print or raise — they are
misses, no-ops, or ``None``.  The module is thread-safe for prune (uses a
lock).
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

# ── defaults ─────────────────────────────────────────────────────────────────

DEFAULT_MAX_AGE = 7 * 24 * 3600.0  # 7 days
DEFAULT_MAX_SIZE = 100 * 1024 * 1024  # 100 MB

_FFMPEG_CMD = "ffmpeg"


# ── helpers ─────────────────────────────────────────────────────────────────


def video_file(video_id: str, cache_dir: str | Path) -> Path | None:
    """Path of the cached video file for *video_id*.

    Returns the first matching ``.mp4`` or ``.webm`` under
    ``cache_dir/videos/<video_id>.<ext>``, or ``None`` when not found.

    (Prototype fix 2026-12-11: this took no *video_id* and raised NameError
    on every call — the module had never actually run.  The videos themselves
    now come from ``video_fetch.ensure_video``.)
    """
    if not cache_dir:
        return None
    base = Path(cache_dir) / "videos"
    for ext in ("mp4", "webm"):
        candidate = base / f"{video_id}.{ext}"
        if candidate.is_file():
            return candidate
    return None


def thumbnail_path(video_id: str, timestamp: float, cache_dir: str | Path) -> Path | None:
    """Canonical path for a thumbnail image.

    Returns the path under ``cache_dir/thumbnails/<video_id>/<ts>.jpg``,
    or ``None`` when *cache_dir* is empty/missing.
    """
    if not cache_dir:
        return None
    return Path(cache_dir) / "thumbnails" / video_id / f"{int(timestamp)}.jpg"


def generate_thumbnail(
    video_id: str,
    timestamp: float,
    cache_dir: str | Path,
) -> Path | None:
    """Generate a single JPEG frame from the cached video.

    Uses ``ffmpeg -ss {ts} -i <cached_video> -frames:v 1 -q:v 2 <out>``.
    Returns the output path on success, ``None`` on failure.
    """
    video = video_file(video_id, cache_dir)
    if video is None:
        return None

    out = thumbnail_path(video_id, timestamp, cache_dir)
    if out is None:
        return None

    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        # -ss before -i: fast but less precise (finds nearest keyframe).
        subprocess.run(
            (
                _FFMPEG_CMD,
                "-ss", str(timestamp),
                "-i", str(video),
                "-frames:v", "1",
                "-q:v", "2",
                "-y",  # overwrite without asking
                str(out),
            ),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if out.is_file() and out.stat().st_size > 0:
            return out
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    return None


# ── cache management ─────────────────────────────────────────────────────────


@dataclass
class ThumbnailCache:
    """Manages the chapter-thumbnail cache.

    *cache_dir* is the base directory (same as ``YoutubeCache.path`` or
    ``default_cache_dir``).  Thumbnails live under
    ``<cache_dir>/thumbnails/``.

    *max_age* (seconds) and *max_size* (bytes) control pruning: files older
    than *max_age* are removed until total cache size is under *max_size*.
    Default 7 days, 100 MB.

    Thread-safe: ``prune()`` uses an internal lock.
    """

    cache_dir: str | Path = ""
    max_age: float = field(default=DEFAULT_MAX_AGE)
    max_size: int = field(default=DEFAULT_MAX_SIZE)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _thumbnails_dir(self) -> Path | None:
        if not self.cache_dir:
            return None
        return Path(self.cache_dir) / "thumbnails"

    def size(self) -> int:
        """Current cache size in bytes (sum of all thumbnail files)."""
        td = self._thumbnails_dir()
        if td is None:
            return 0
        total = 0
        try:
            for f in td.rglob("*.jpg"):
                total += f.stat().st_size
        except (OSError, RuntimeError):
            pass
        return total

    def update_settings(self, max_age: float | None = None,
                        max_size: int | None = None) -> None:
        """Change cache limits.  New limits take effect on the next ``prune()``."""
        with self._lock:
            if max_age is not None:
                self.max_age = max_age
            if max_size is not None:
                self.max_size = max_size

    def prune(self) -> None:
        """Remove old/thumbnail files to respect ``max_age`` and ``max_size``.

        Removes files older than ``max_age`` (by modification time).  When
        the cache exceeds ``max_size``, removes oldest files until under the
        limit.
        """
        td = self._thumbnails_dir()
        if td is None:
            return
        now = time.time()

        # Phase 1: remove files older than max_age.
        try:
            files: list[tuple[float, Path]] = []
            for f in td.rglob("*.jpg"):
                try:
                    mtime = f.stat().st_mtime
                    if now - mtime >= self.max_age:
                        f.unlink(missing_ok=True)
                    else:
                        files.append((mtime, f))
                except (OSError, RuntimeError):
                    pass
        except (OSError, RuntimeError):
            return

        # Phase 2: remove oldest files until total < max_size.
        try:
            current_size = sum(f.stat().st_size for _, f in files)
            files.sort()  # by mtime (oldest first)
            for _, f in files:
                if current_size <= self.max_size:
                    break
                current_size -= f.stat().st_size
                f.unlink(missing_ok=True)
        except (OSError, RuntimeError):
            pass


def start_background_pruner(
    cache: ThumbnailCache,
    interval: float = 300.0,
) -> threading.Thread:
    """Start a daemon thread that prunes the thumbnail cache every
    *interval* seconds (default 5 minutes).

    Returns the thread handle (the thread runs until the process exits).
    """

    def _pruner() -> None:
        while True:
            time.sleep(interval)
            cache.prune()

    t = threading.Thread(target=_pruner, daemon=True, name="thumbnail-pruner")
    t.start()
    return t
