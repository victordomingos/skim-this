"""Prototype (2026-12-11) — low-quality video acquisition for chapter thumbs.

Chapter thumbnails (``chapter_thumbnails``) need the video file under
``<cache_dir>/videos/<video_id>.<ext>``; the app never downloaded videos
(``skip_download: True`` everywhere), so the thumbnails module always missed
and the chapter cards never showed an image.  ``ensure_video`` fills that
gap: one small download (worst quality, a few MB) per video, skipped when
the file already exists.

Two triggers (option a+b, user 2026-12-11):

- ``jobs.run`` pre-generates the thumbnails after a run (async thread) —
  the download happens there, off the critical path.
- ``WebCore._chapter_thumb`` falls back to a download when nothing is
  cached (option b): an old report's first image request pays for it.

Design notes:

- **Silent failures**, like the rest of the cache layer: ``None`` on any
  problem, never raises — a YouTube rate limit must not break a report.
- **Cooldown**: a failed download is not retried for ``FAILED_COOLDOWN``
  seconds (in memory only; a server restart clears it).
- **Cap**: at most ``MAX_VIDEOS`` files are kept under ``videos/``; the
  oldest (by mtime) are pruned after each successful download.  The
  thumbnail pruner (``ThumbnailCache``) manages the JPEGs separately.
- **Serialised**: one lock — a lazy endpoint request waits for an in-flight
  download instead of starting a second one for the same video.

Not yet done (follow-ups after the user's test pass): a settings toggle and
integration with the storage-clear route.  The jobs wiring landed with the
thumb-skeleton prototype (2026-12-12): the chapters events schedule the
frames mid-run, the post-run block is a fallback, and the wiring is tested
(the module and the endpoint were covered before).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .chapter_thumbnails import video_file

# YouTube ids are 11 chars of [A-Za-z0-9_-]; a laxer pattern keeps the door
# open for other sources and test ids while still blocking path traversal.
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{4,20}$")

MAX_VIDEOS = 8
FAILED_COOLDOWN = 600.0  # seconds

_LOCK = threading.Lock()
_FAILED: dict[str, float] = {}


def _pick_format_id(formats: list[dict]) -> str | None:
    """The smallest video-only format id — frames, not fidelity.

    The yt-dlp selector syntax ("worst", "b", "worst[ext=mp4]/worst") fails
    with "Requested format is not available" on some videos while explicit
    format ids work (live test, 2026-12-12, video 5pa1APg86Eg), so the
    choice is made here instead.  Video-only: no audio merge, smaller file.
    """
    videos = [f for f in formats
              if f.get("vcodec") not in (None, "none") and f.get("format_id")]
    if not videos:
        return None
    videos.sort(key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))
    return str(videos[0]["format_id"])


def _download_with_ytdlp(url: str, outtmpl: str) -> None:
    """One yt-dlp download of the smallest video stream (the seam the tests
    patch).  Raises whatever yt-dlp raises; the caller silences it."""
    import yt_dlp

    base = {"quiet": True, "no_warnings": True, "noprogress": True,
            "retries": 2, "socket_timeout": 30}
    with yt_dlp.YoutubeDL(base) as ydl:
        info = ydl.extract_info(url, download=False)
    fmt = _pick_format_id(info.get("formats") or [])
    if fmt is None:
        raise RuntimeError("no video format available")
    with yt_dlp.YoutubeDL({**base, "outtmpl": outtmpl, "format": fmt}) as ydl:
        ydl.download([url])


def _prune_videos(cache_dir: str | Path) -> None:
    """Keep at most ``MAX_VIDEOS`` files under ``videos/`` (oldest mtime out)."""
    videos = Path(cache_dir) / "videos"
    try:
        files = [f for f in videos.iterdir()
                 if f.is_file() and f.suffix in (".mp4", ".webm")]
        files.sort(key=lambda f: f.stat().st_mtime)
    except OSError:
        return
    for f in files[:max(0, len(files) - MAX_VIDEOS)]:
        try:
            f.unlink(missing_ok=True)
        except OSError:
            pass


def ensure_video(video_id: str, url: str,
                 cache_dir: str | Path | None) -> Path | None:
    """Return the cached low-quality video for *video_id*, downloading it once.

    ``None`` when the id is unsafe, there is no cache dir, the download
    fails, or a recent failure is still within its cooldown.  Never raises.
    """
    if not cache_dir or not _SAFE_ID.match(video_id or ""):
        return None
    with _LOCK:
        existing = video_file(video_id, cache_dir)
        if existing is not None:
            return existing
        now = time.monotonic()
        if now - _FAILED.get(video_id, 0.0) < FAILED_COOLDOWN:
            return None  # a recent failure: do not hammer YouTube
        videos = Path(cache_dir) / "videos"
        try:
            videos.mkdir(parents=True, exist_ok=True)
            _download_with_ytdlp(url, str(videos / f"{video_id}.%(ext)s"))
        except Exception:  # pylint: disable=broad-exception-caught
            _FAILED[video_id] = now
            return None
        out = video_file(video_id, cache_dir)
        if out is None:
            _FAILED[video_id] = now
            return None
        _prune_videos(cache_dir)
        _FAILED.pop(video_id, None)
        return out