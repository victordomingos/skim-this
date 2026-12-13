"""YouTube metadata and transcript extraction.

Network code lives here exclusively; everything else stays offline and pure.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import yt_dlp
from yt_dlp.networking.exceptions import HTTPError
from youtube_transcript_api import (
    NoTranscriptFound,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
)

from youtube_transcript_api import IpBlocked

_BLOCKED_EXCEPTIONS = (RequestBlocked, IpBlocked)

from skim_this.models import Transcript, TranscriptLine, Content


def _extract_ytdlp_reason(message: str) -> str:
    """Extract a human-readable reason from a yt-dlp error message.

    Returns the first line, with these parts stripped from the front:
    - a leading ``ERROR:``
    - a ``[tag]`` token (e.g. ``[youtube]``)
    - an ``<11-character video-id>`` (``:`` before the real message;
      letters, digits, ``_`` and ``-``);
    - `` Use --`` and everything after it (yt-dlp's own advice names
      options skim does not have);

    then the result is stripped.  An empty string means no reason.
    """
    # Work with the raw (unlowered) message so we can do selective
    # case-insensitive checks below.
    text = message
    # Take only the first line (skip empty messages).
    lines = text.splitlines()
    if not lines:
        return ""
    text = lines[0]
    # Strip a leading "ERROR:" (case-insensitive).
    text = re.sub(r"^\s*ERROR\s*:\s*", "", text)
    # Strip a leading [...] tag (yt-dlp source identifier).
    text = re.sub(r"^\s*\[.*?\]\s*", "", text)
    # Strip a <video-id> prefix (11 characters followed by a colon).
    text = re.sub(r"^\s*<?[A-Za-z0-9_-]{11}>?:\s*", "", text)
    # Drop yt-dlp's advice starting with " Use --".
    idx = text.find(" Use --")
    if idx != -1:
        text = text[:idx]
    return text.strip()

# ── Shared yt-dlp options ────────────────────────────────────────────────────


def _ytdlp_opts() -> dict:
    """Return the options dict used for both metadata and transcript fallback."""
    return {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "js_runtimes": dict(_JS_RUNTIMES),
    }


# JavaScript runtimes yt-dlp may use, in preference order.
# yt-dlp picks whichever are installed on the host.
# Pass a copy because _clean_js_runtimes pops keys.
_JS_RUNTIMES = {"deno": {}, "bun": {}, "node": {}}


# ── Language code matching ---------------------------------------------------


def _match_language(requested: str, available: list[str]) -> str | None:
    """Find the best matching transcript language code.

    Normalises both the request and available codes (lowercase, ``_`` →
    ``-``) and selects, by this priority:

    1. **Exact code** (case-insensitive): ``"pt-pt"`` → ``"pt-PT"``.
    2. **Base code alone**: ``"pt-pt"`` → ``"pt"``.
    3. **Any code with the same base**: ``"pt"`` → ``"pt-BR"``;
       ``"de"`` → ``"de-DE"``.

    Respects the order of *available* (manual captions before
    auto-generated).  Returns ``None`` when no match is found.

    Examples
    --------
    >>> _match_language("pt", ["en", "pt-BR"])
    'pt-BR'
    >>> _match_language("pt-pt", ["pt-BR", "pt-PT"])
    'pt-PT'
    >>> _match_language("pt-pt", ["pt-BR"])
    'pt-BR'
    >>> _match_language("en", ["en-US", "es"])
    'en-US'
    >>> _match_language("fr", ["en", "de"])
    """
    requested_norm = requested.strip().lower().replace("_", "-")
    base = requested_norm.split("-")[0]  # e.g. "pt" or "en"

    for code in available:
        code_lower = code.lower()
        # 1) Exact match (case-insensitive)
        if code_lower == requested_norm:
            return code

    for code in available:
        code_lower = code.lower()
        # 2) Exact base match (code alone, e.g. "pt")
        if code_lower == base:
            return code

    for code in available:
        code_base = code.split("-")[0].lower()
        # 3) Any variant with the same base (e.g. "pt" → "pt-BR")
        if code_base == base:
            return code

    return None


def _first_json3(entries: list[dict]) -> str | None:
    """Return the URL of a json3-format entry, or *None*."""
    for e in entries:
        if e.get("ext") == "json3":
            return e["url"]
    return None


# ── Exceptions ----------------------------------------------------------------

class YoutubeError(Exception):
    """Base for all youtube-module errors."""


class InvalidUrlError(YoutubeError):
    """URL does not contain a recognizable YouTube video ID."""


class VideoNotFoundError(YoutubeError):
    """Video does not exist or is removed."""


class VideoUnavailableError(YoutubeError):
    """Video exists but is unavailable (age-restricted, region-locked)."""


class NoTranscriptError(YoutubeError):
    """No transcript/captions are available for this video."""


class TranscriptBlockedError(YoutubeError):
    """Transcript request was blocked (IP rate-limited by YouTube)."""


# ── URL parsing ---------------------------------------------------------------

_ACCEPTED_HOSTS = frozenset((
    "youtube.com", "www.youtube.com",
    "m.youtube.com", "music.youtube.com",
    "youtube-nocookie.com", "www.youtube-nocookie.com",
    "youtu.be",
))

_VIDEO_ID_RE = re.compile(r"([A-Za-z0-9_-]{11})")


def parse_video_id(url: str) -> str:
    """Extract the 11-char YouTube video ID from a URL.

    Accepts only recognised YouTube hosts and recognised URL
    shapes (``/watch?v=ID``, ``/shorts/ID``, ``/embed/ID``,
    ``/live/ID``, ``/v/ID``, ``youtu.be/ID``).  Also accepts
    bare 11-char IDs and URLs without a scheme (``http://`` or
    no scheme).  Raises :exc:`InvalidUrlError` for everything else.
    """
    url = url.strip()

    # 1) Bare 11-char ID
    if _VIDEO_ID_RE.fullmatch(url):
        return url

    # 2) Normalise: ensure a scheme so urlparse works.
    #    Malformed strings (e.g. "[/b]") may raise ValueError
    #    from urlparse's IPv6 handling — treat them as invalid.
    try:
        parsed = urlparse(url)
        if not parsed.scheme:
            url = "http://" + url
            parsed = urlparse(url)
    except ValueError:
        raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    # 3) Scheme must be http or https (already validated)
    if parsed.scheme not in ("http", "https"):
        raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    # 4) Host check
    host = parsed.hostname  # strip brackets from IPv6, lower-cased
    if not host or host.lower() not in _ACCEPTED_HOSTS:
        raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    # 5) Path-based forms (youtu.be, /shorts/, /embed/, /live/, /v/)
    path_parts = parsed.path.split("/")

    # youtu.be/<ID>  (or with query)
    if parsed.netloc.endswith("youtu.be") and len(path_parts) >= 2:
        candidate = path_parts[1]
        if _VIDEO_ID_RE.fullmatch(candidate):
            return candidate
        raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    # youtube.com/shorts/<ID>, /embed/<ID>, /live/<ID>, /v/<ID>
    # path is "/shorts/abc123DEF01" -> ['', 'shorts', 'abc123DEF01']
    if len(path_parts) >= 3:
        seg1 = path_parts[1].lower()
        if seg1 in ("shorts", "embed", "live", "v"):
            candidate = path_parts[2]
            if _VIDEO_ID_RE.fullmatch(candidate):
                return candidate
            raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    # 6) Query-based form: only /watch?v=<ID>
    qs = parse_qs(parsed.query, keep_blank_values=True)
    vids: list[str] = qs.get("v", [])
    if vids:
        # ?v= is only valid when the path is /watch (with or without trailing /)
        path = parsed.path.rstrip("/")
        if path == "/watch":
            candidate = vids[0]
            if _VIDEO_ID_RE.fullmatch(candidate):
                return candidate
            raise InvalidUrlError(f"Not a valid YouTube URL: {url}")

    raise InvalidUrlError(f"Not a valid YouTube URL: {url}")


# ── Metadata fetching ---------------------------------------------------------

def fetch_metadata(url: str) -> Content:
    """Fetch video metadata via yt-dlp (no download).

    Validates the URL, builds the canonical ``youtube.com`` URL for
    yt-dlp, and preserves the original URL on the returned ``Content``.

    Maps yt-dlp info dict fields to the Content dataclass; raises
    VideoNotFoundError or VideoUnavailableError on failure.  For a
    DownloadError whose message does not speak of a gone video (private,
    deleted, removed, terminated, does not exist, not found),
    VideoUnavailableError carries YouTube's own reason.
    """
    video_id = parse_video_id(url)
    canonical = f"https://www.youtube.com/watch?v={video_id}"
    info: dict[str, Any] = {}
    try:
        with yt_dlp.YoutubeDL(_ytdlp_opts()) as ydl:
            info = ydl.extract_info(canonical, download=False)
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc).lower()
        if (
            "not found" in msg
            or "deleted" in msg
            or "private" in msg
            or "removed" in msg
            or "terminated" in msg
            or "does not exist" in msg
        ):
            raise VideoNotFoundError("Video not found (deleted or private?)") from exc
        reason = _extract_ytdlp_reason(str(exc))
        if not reason:
            raise VideoUnavailableError(
                "Video unavailable (YouTube gave no reason)"
            ) from exc
        raise VideoUnavailableError(f"Video unavailable (YouTube: {reason})") from exc

    if not info:
        raise VideoNotFoundError("Video not found (deleted or private?)")

    # Save caption tracks for the fallback path (may be used later if
    # youtube-transcript-api is IP-blocked).
    caption_tracks: dict[str, object] | None = None
    subs = info.get("subtitles")
    auto_subs = info.get("automatic_captions")
    if subs is not None or auto_subs is not None:
        caption_tracks = {}
        if subs is not None:
            caption_tracks["subtitles"] = subs
        if auto_subs is not None:
            caption_tracks["automatic_captions"] = auto_subs

    # Construct the highest-res YouTube thumbnail URL (deterministic).
    # YouTube serves a 404 placeholder when ``maxresdefault`` does not
    # exist; fall back to ``sddefault`` (standard-definition) in that
    # case.
    thumb_id = info.get("id", video_id)
    max_res = f"https://img.youtube.com/vi/{thumb_id}/maxresdefault.jpg"
    sd_res = f"https://img.youtube.com/vi/{thumb_id}/sddefault.jpg"
    thumbnail_url: str | None = None
    try:
        import urllib.request
        req = urllib.request.Request(max_res, method="HEAD")
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                thumbnail_url = max_res
    except Exception:
        pass  # 404 / network → fall through to sddefault below
    if thumbnail_url is None:
        thumbnail_url = sd_res

    # Resolution: highest video-only format height → label.
    resolution: str | None = None
    video_formats = [
        f for f in info.get("formats", [])
        if f.get("vcodec") is not None and f.get("vcodec") != "none"
    ]
    if video_formats:
        max_fmt = max(video_formats, key=lambda f: f.get("height", 0))
        max_h = max_fmt.get("height")
        if max_h:
            if max_h >= 2160:
                resolution = "4K (2160p)"
            elif max_h >= 1440:
                resolution = "1440p (QHD)"
            elif max_h >= 1080:
                resolution = "1080p (HD)"
            elif max_h >= 720:
                resolution = "720p (HD)"
            elif max_h >= 480:
                resolution = "480p (SD)"

    # YouTube engagement stats (from yt-dlp, no LLM needed).
    view_count: int | None = info.get("view_count")
    like_count: int | None = info.get("like_count")
    comment_count: int | None = info.get("comment_count")

    return Content(
        url=url,
        video_id=thumb_id,
        title=info.get("title", "Untitled"),
        description=info.get("description", ""),
        channel=info.get("channel", info.get("uploader", "Unknown")),
        duration=info.get("duration", 0),
        upload_date=info.get("upload_date"),
        caption_tracks=caption_tracks,
        chapters=_extract_chapters(info, info.get("duration", 0)),
        thumbnail_url=thumbnail_url,
        resolution=resolution,
        view_count=view_count,
        like_count=like_count,
        comment_count=comment_count,
    )


def _extract_chapters(
    info: dict[str, object], duration: int | None,
) -> tuple[Chapter, ...]:
    """Extract chapters from yt-dlp's *info* dict.

    Returns an empty tuple when chapters is not a list.  Each entry that is
    a dict with a numeric ``start_time`` becomes a ``Chapter``; entries that
    are not dicts or have no numeric start_time are skipped (a bool is not
    a number).  Chapters are sorted by start time.  Missing or non-numeric
    ``end_time`` falls back to the next chapter's start, or *duration* for
    the last one; when *duration* is missing or ``None`` (e.g. a live
    video) the last chapter ends where it starts.  A missing title becomes
    the empty string.
    """
    from skim_this.models import Chapter

    raw = info.get("chapters")
    if not isinstance(raw, list):
        return ()

    valid: list[dict[str, object]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        start = entry.get("start_time")
        if start is None or isinstance(start, bool) or not isinstance(start, (int, float)):
            continue
        valid.append(entry)

    valid.sort(key=lambda e: e["start_time"])  # type: ignore[no-any-return]

    chapters: list[Chapter] = []
    for i, entry in enumerate(valid):
        start = float(entry["start_time"])
        end: float | None = entry.get("end_time")
        if end is None or isinstance(end, bool) or not isinstance(end, (int, float)):
            if i + 1 < len(valid):
                end = float(valid[i + 1]["start_time"])
            elif isinstance(duration, (int, float)) and not isinstance(duration, bool):
                # Last chapter: ends where the video ends.
                end = float(duration)
            else:
                # No duration (e.g. a live video): ends where it starts.
                end = start
        title = entry.get("title", "") or ""
        chapters.append(Chapter(start=start, end=float(end), title=title))

    return tuple(chapters)


# ── Transcript fetching -------------------------------------------------------


def fetch_transcript(content: Content, lang: str | None = None) -> Transcript:
    """Fetch a video transcript with fallback: lang → en → any.

    Uses the 1.x ``youtube-transcript-api``:

    1. Calls ``api.list(video_id)`` exactly once.
    2. If ``lang`` is given, tries ``find_transcript([lang])``;
       if it fails with ``NoTranscriptFound``, tries ``find_transcript(["en"])``.
    3. If no language is given (or both fail), also tries
       ``find_transcript(["en"])`` before iterating all transcripts —
       this ensures English is preferred over manual captions in other
       languages (e.g. a video with ``es`` manual + ``en`` auto gives
       ``en``, not ``es``).
    4. Final fallback: iterates the ``TranscriptList`` and returns the
       first available transcript (manual captions before auto-generated).
    5. **IP-block fallback**: when the API raises
       ``TranscriptBlockedError`` (from ``RequestBlocked`` or
       ``IpBlocked``) and ``content.caption_tracks`` was populated by
       :func:`fetch_metadata`, this function attempts to download
       captions via yt-dlp's ``extract_info`` using
       :func:`_fetch_transcript_ytdlp`.  If the fallback also fails
       with ``TranscriptBlockedError`` or ``NoTranscriptError``, the
       **original** API error is re-raised (the root cause is the IP
       block, not the fallback).  Other errors (e.g.
       ``NoTranscriptError`` from the API) do **not** activate the
       fallback.

    ``NoTranscriptFound`` and ``TranscriptsDisabled`` (plus an empty
    transcript list) become ``NoTranscriptError``.  ``VideoUnavailable``
    becomes ``VideoUnavailableError``.  IP blocks
    (``RequestBlocked``, ``IpBlocked``) become ``TranscriptBlockedError``.
    All other errors — network failures, bugs — are propagated unchanged.
    """
    from youtube_transcript_api import YouTubeTranscriptApi

    api = YouTubeTranscriptApi()
    video_id = content.video_id

    try:
        transcript_list = api.list(video_id)
    except VideoUnavailable:
        raise VideoUnavailableError(
            "Video unavailable (age-restricted or region-locked?)"
        )
    except TranscriptsDisabled:
        raise NoTranscriptError(
            "Subtitles are disabled for this video"
        )
    except _BLOCKED_EXCEPTIONS as blocked:
        # 5) yt-dlp fallback: try to get captions from caption_tracks
        if content.caption_tracks is not None:
            try:
                return _fetch_transcript_ytdlp(content, lang)
            except (TranscriptBlockedError, NoTranscriptError):
                raise TranscriptBlockedError(
                    "YouTube blocked the transcript request (IP rate-limited).",
                ) from blocked
        raise TranscriptBlockedError(
            "YouTube blocked the transcript request (IP rate-limited)."
        ) from blocked

    # 1) Try requested language
    available = [t.language_code for t in transcript_list]
    try:
        if lang is not None:
            matched = _match_language(lang, available)
            if matched is not None:
                try:
                    return _fetch_from_list(transcript_list, [matched], video_id)
                except NoTranscriptFound:
                    pass  # fall through to English

            # 2) Try English (even when lang was specified but not found)
            #    Use _match_language so "en" can match "en-US" etc.
            en_matched = _match_language("en", available)
            try:
                return _fetch_from_list(transcript_list, [en_matched or "en"], video_id)
            except NoTranscriptFound:
                pass  # fall through to "any"
        else:
            # lang is None: also try English before iterating all transcripts,
            # so that "English-first" (lang → en → any) holds even when
            # the user did not specify a language.
            en_matched = _match_language("en", available)
            try:
                return _fetch_from_list(transcript_list, [en_matched or "en"], video_id)
            except NoTranscriptFound:
                pass  # fall through to "any"

        # 3) Fallback: iterate all transcripts (manual first)
        try:
            return _fetch_from_list(transcript_list, None, video_id)
        except NoTranscriptFound:
            pass

        raise NoTranscriptError("No transcript available for this video")
    except TranscriptBlockedError:
        # 5) yt-dlp fallback: transcript.fetch() was IP-blocked
        if content.caption_tracks is not None:
            try:
                return _fetch_transcript_ytdlp(content, lang)
            except (TranscriptBlockedError, NoTranscriptError):
                raise TranscriptBlockedError(
                    "YouTube blocked the transcript request (IP rate-limited).",
                )
        raise


def _fetch_from_list(
    transcript_list: Any, lang_codes: list[str] | None, video_id: str
) -> Transcript:
    """Fetch a transcript from a TranscriptList.

    If *lang_codes* is given, calls ``find_transcript(lang_codes)``.
    If *lang_codes* is ``None``, iterates the ``TranscriptList`` and
    returns the first transcript, then calls ``.fetch()`` on it.

    Raises ``NoTranscriptFound`` when no matching transcript is found,
    and ``TranscriptsDisabled`` when captions are disabled (becomes
    ``NoTranscriptError``).  ``VideoUnavailable`` becomes
    ``VideoUnavailableError``.  IP blocks
    (``RequestBlocked``, ``IpBlocked``) become ``TranscriptBlockedError``.
    All other exceptions propagate (network errors, bugs).
    """
    if lang_codes is not None:
        try:
            transcript = transcript_list.find_transcript(lang_codes)
        except VideoUnavailable:
            raise VideoUnavailableError(
                "Video unavailable (age-restricted or region-locked?)"
            )
        except TranscriptsDisabled:
            raise NoTranscriptError(
                "Subtitles are disabled for this video"
            )
        except _BLOCKED_EXCEPTIONS:
            raise TranscriptBlockedError(
                "YouTube blocked the transcript request (IP rate-limited)."
            )
    else:
        # Iterate all transcripts; pick the first one.
        try:
            transcript = next(iter(transcript_list))
        except StopIteration:
            raise NoTranscriptFound(
                video_id=video_id,
                requested_language_codes=[],
                transcript_data=transcript_list,
            )
        except _BLOCKED_EXCEPTIONS:
            raise TranscriptBlockedError(
                "YouTube blocked the transcript request (IP rate-limited)."
            )

    try:
        snippets = transcript.fetch()
    except VideoUnavailable:
        raise VideoUnavailableError(
            "Video unavailable (age-restricted or region-locked?)"
        )
    except TranscriptsDisabled:
        raise NoTranscriptError(
            "Subtitles are disabled for this video"
        )
    except _BLOCKED_EXCEPTIONS:
        raise TranscriptBlockedError(
            "YouTube blocked the transcript request (IP rate-limited)."
        )

    return Transcript(
        language=transcript.language_code,
        lines=[
            TranscriptLine(start=snap.start, text=snap.text)
            for snap in snippets
        ],
    )


# ── ytdlp transcript fallback --------------------------------------------------


def _parse_json3(text: str) -> list[TranscriptLine]:
    """Parse a json3 caption file into TranscriptLines.

    The json3 format is::

        {"events": [{"tStartMs": 1360, "segs": [{"utf8": "texto"}, …]}, …]}

    This parser is deliberately tolerant:
    - events without ``segs`` are skipped;
    - events without ``tStartMs`` get ``start = 0``;
    - segments without ``utf8`` are skipped;
    - events whose text collapses to empty are skipped;
    - any non-dict top-level body raises ``NoTranscriptError``.

    When the parsed result yields zero lines, a :class:`NoTranscriptError`
    is raised so the caller can treat it as a failed fallback.
    """
    import json

    import re as _re

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        raise NoTranscriptError("Invalid json3 data")

    if not isinstance(data, dict):
        raise NoTranscriptError("Invalid json3: expected object, got " + type(data).__name__)

    events = data.get("events")
    if not isinstance(events, list):
        raise NoTranscriptError("Invalid json3: missing 'events' array")

    # Pre-compiled regex for collapsing whitespace
    _collapse_spaces = _re.compile(r"[ \t\r\n]+")

    lines: list[TranscriptLine] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        segs = event.get("segs")
        if not segs or not isinstance(segs, list):
            continue
        # Collect text from all segments in this event
        parts: list[str] = []
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            utf8 = seg.get("utf8")
            if utf8 is not None:
                parts.append(utf8)  # no strip — handled together below
        if not parts:
            continue
        raw_text = "".join(parts)
        # Replace newlines with spaces, collapse multiple whitespace to one, strip
        text = _collapse_spaces.sub(" ", raw_text).strip()
        if not text:
            continue  # skip events that collapse to empty
        start_ms = event.get("tStartMs")
        start = start_ms / 1000.0 if start_ms is not None else 0.0
        lines.append(TranscriptLine(start=start, text=text))

    if not lines:
        raise NoTranscriptError("No extractable text in json3")

    return lines


def _fetch_transcript_ytdlp(content: Content, lang: str | None = None) -> Transcript:
    """Fetch a transcript using yt-dlp's subtitle download (fallback path).

    Selects the best caption track, downloads it via yt-dlp's internal
    ``urlopen``, parses the ``json3`` format, and returns a
    :class:`Transcript`.

    Track selection (manual first, then automatic):

    1. **Manual subtitles** (``subtitles``): match by requested language
       (``_match_language``), then English, then first available —
       but **only** entries with ``ext == "json3"`` are considered.
       When a manual track has no json3 entry, the selection falls
       through to the next manual track, and eventually to the automatic
       captions.
    2. **Automatic captions** (``automatic_captions``): only tracks whose
       key ends in ``-orig`` (originals); translated auto-captions are
       ignored.  Selection follows the same order: requested language
       match → English → first available.

    Raises ``NoTranscriptError`` when no usable track exists.  Raises
    ``TranscriptBlockedError`` when the download returns HTTP 429/403
    (rate-limited by YouTube).
    """
    caption_tracks = content.caption_tracks
    if not caption_tracks:
        raise NoTranscriptError("No caption tracks available")

    subs = caption_tracks.get("subtitles") or {}
    auto_captions = caption_tracks.get("automatic_captions") or {}

    chosen_url: str | None = None
    chosen_lang: str | None = None

    # 1) Try manual subtitles (json3 entries only)
    if subs:
        if lang is not None:
            matched = _match_language(lang, list(subs))
            if matched is not None:
                chosen_url = _first_json3(subs[matched])
                chosen_lang = matched
        if chosen_url is None:
            en_matched = _match_language("en", list(subs))
            if en_matched is not None:
                chosen_url = _first_json3(subs[en_matched])
                chosen_lang = en_matched
        if chosen_url is None:
            # No json3 in any manual track → fall through to auto-captions
            pass  # selected stays None, continues to step 2

    # 2) Automatic captions: only -orig tracks (json3 entries only)
    if chosen_url is None and auto_captions:
        orig_keys = [k for k in auto_captions if k.endswith("-orig")]
        if orig_keys:
            # Selection: lang match → en → first (same order as manual)
            if lang is not None:
                matched = _match_language(lang, orig_keys)
                if matched is not None:
                    chosen_url = _first_json3(auto_captions[matched])
                    # Strip -orig for the transcript language
                    chosen_lang = matched[:-5] if matched.endswith("-orig") else matched
            if chosen_url is None:
                en_matched = _match_language("en", orig_keys)
                if en_matched is not None:
                    chosen_url = _first_json3(auto_captions[en_matched])
                    chosen_lang = (
                        en_matched[:-5]
                        if en_matched.endswith("-orig")
                        else en_matched
                    )
            if chosen_url is None:
                # No json3 in any -orig → take first -orig with json3
                for k in orig_keys:
                    u = _first_json3(auto_captions[k])
                    if u is not None:
                        chosen_url = u
                        chosen_lang = (
                            k[:-5] if k.endswith("-orig") else k
                        )
                        break

    if chosen_url is None:
        raise NoTranscriptError("No usable caption track found")

    # Download and parse the json3 content
    raw = _download_json3(chosen_url)
    return Transcript(
        language=chosen_lang or "en",
        lines=_parse_json3(raw),
    )


def _download_json3(url: str) -> str:
    """Download one caption track's json3 content; ``TranscriptBlockedError``
    on a 429/403 (YouTube blocked the download)."""
    with yt_dlp.YoutubeDL(_ytdlp_opts()) as ydl:
        try:
            response = ydl.urlopen(url)
            raw = response.read()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
        except HTTPError as exc:
            raise TranscriptBlockedError(
                f"YouTube blocked the transcript download (HTTP {exc.status}).",
            ) from exc
    return raw


def fetch_translated(content: Content, lang: str) -> Transcript | None:
    """The caption track for *lang* when it is not the original — Área 29.

    YouTube's automatic captions carry translated tracks besides the
    originals (``-orig`` marks the original; :func:`fetch_transcript` takes
    those).  This looks for a track matching *lang*: manual subtitles
    first, then the translated automatic captions.  ``None`` when nothing
    matches — the caller falls back to an LLM translation (the popup's
    "Get translation" button).
    """
    caption_tracks = content.caption_tracks
    if not caption_tracks:
        return None
    subs = caption_tracks.get("subtitles") or {}
    auto_captions = caption_tracks.get("automatic_captions") or {}

    chosen_url: str | None = None
    chosen_lang: str | None = None

    # 1) Manual subtitles matching *lang* (json3 entries only).
    if subs:
        matched = _match_language(lang, list(subs))
        if matched is not None:
            chosen_url = _first_json3(subs[matched])
            chosen_lang = matched

    # 2) Translated automatic captions (never the -orig ones).
    if chosen_url is None and auto_captions:
        translated = [k for k in auto_captions if not k.endswith("-orig")]
        matched = _match_language(lang, translated)
        if matched is not None:
            chosen_url = _first_json3(auto_captions[matched])
            chosen_lang = matched

    if chosen_url is None:
        return None

    try:
        raw = _download_json3(chosen_url)
    except TranscriptBlockedError:
        raise  # a blocked download is a failure, not a miss
    return Transcript(
        language=chosen_lang or lang,
        lines=_parse_json3(raw),
    )
