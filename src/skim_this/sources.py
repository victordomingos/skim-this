"""Source adapters for skim-this.

One adapter per source kind; each returns the ``(Content, Transcript | None)``
pair that :func:`~skim_this.pipeline.run` already consumes (so ``pipeline.run``
stays untouched):

- **``YoutubeSource(url)``** — wraps today's fetchers
  (:func:`~skim_this.youtube.fetch_metadata`,
  :func:`~skim_this.youtube.fetch_transcript`) plus cache. Same behavior and
  errors as before.
- **``TextSource(text, *, title=None, description=None, file_name=None)``** —
  the text becomes a "transcript" (lines of zero timestamps; ``word_count``
  computed as elsewhere in the codebase); ``duration=0``, ``video_id=""``,
  ``url="text:"``.  Title default: first non-empty line truncated to 80
  chars, else ``"Text"``.  Empty/whitespace-only text → clear error.
  **``file_name``** (optional): when set → ``source_kind="file"``, title
  falls back to the file's stem; without it, kind stays ``"text"``.
- **``WebpageSource(url)``** — fetches a web page, strips HTML, returns a
  ``Content`` (``source_kind="webpage"``, ``duration=0``) and a
  zero-timestamp ``Transcript`` from the extracted text blocks.

``__all__`` names are re-exported from :mod:`skim_this.api` (task 06).
"""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.error import HTTPError as UrllibHTTPError, URLError
from urllib.request import Request, urlopen

from .models import Content, SOURCE_FILE, SOURCE_TEXT, SOURCE_WEBPAGE, SOURCE_YOUTUBE, Transcript, TranscriptLine
from .youtube import fetch_metadata, fetch_transcript, parse_video_id


# ── Exceptions ---------------------------------------------------------------


class SourceError(Exception):
    """Base for all source-adapter errors."""


# ── Webpage-specific exceptions -----------------------------------------------


class WebpageError(SourceError):
    """Base for WebpageSource errors."""


class WebpageFetchError(WebpageError):
    """Network failure: non-2xx, timeout, or DNS error."""

    def __init__(self, message: str, status: int | None = None, url: str | None = None) -> None:
        self.status = status
        self.url = url
        super().__init__(message)


class WebpageNoTextError(WebpageError):
    """Extracted text is below a minimum useful size."""


class TextEmptyError(SourceError):
    """Text is empty or whitespace-only."""


# ── File-specific exceptions -------------------------------------------------


class FileError(SourceError):
    """Base for FileSource errors."""


class FileNotAllowedError(FileError):
    """File extension is not on the allowlist."""

    def __init__(self, message: str, extension: str | None = None) -> None:
        self.extension = extension
        super().__init__(message)


class FileReadError(FileError):
    """Could not read or decode the file."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


# ── Shared builder -----------------------------------------------------------


def text_to_content(
    text: str,
    *,
    title: str | None = None,
    description: str | None = None,
    file_name: str | None = None,
) -> tuple[Content, Transcript]:
    """Build ``(Content, Transcript)`` from raw text.

    *text* becomes a transcript with lines of zero timestamps;
    ``word_count`` is computed as elsewhere in the codebase
  ('''.split())``.

    Returns a ``Content`` with:

    - ``url="text:"``, ``video_id=""``
    - ``source_kind="file"`` when *file_name* is set (title falls back to
      the file's stem), otherwise ``"text"``
    - ``description``: if *file_name* is set, appends the original file
      name in parentheses (least invasive way to keep the name visible)

    Title priority: explicit *title* > first non-empty line truncated to 80
    chars > (when *file_name* is set) file stem > ``"Text"``.

    Raises :exc:`TextEmptyError` on empty/whitespace-only text.
    """
    if not text or not text.strip():
        raise TextEmptyError("Text is empty or whitespace-only")

    # Title: explicit > file stem (when file_name) > first non-empty line (80) > "Text"
    if title is not None:
        display_title = title
    elif file_name is not None:
        display_title = Path(file_name).stem
    else:
        first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
        if first_line:
            display_title = first_line[:80]
        else:
            display_title = "Text"

    # Source kind and description
    if file_name is not None:
        source_kind = SOURCE_FILE
        desc = description or ""
        if desc:
            desc = desc + f" (from {file_name})"
        else:
            desc = f"(from {file_name})"
    else:
        source_kind = SOURCE_TEXT
        desc = description or ""

    lines = [TranscriptLine(start=0.0, text=ln) for ln in text.splitlines()]

    content = Content(
        url="text:",
        video_id="",
        title=display_title,
        description=desc,
        channel="",
        duration=0,
        source_kind=source_kind,
    )
    transcript = Transcript(language="", lines=lines)

    return content, transcript


# ── YoutubeSource -------------------------------------------------------------


class YoutubeSource:
    """Wraps today's YouTube fetchers + cache.

    Behaves exactly as the ``fetch_metadata`` / ``fetch_transcript`` pair
    passed to :func:`~skim_this.pipeline.run` (the default pair pulls from
    :mod:`~skim_this.youtube`).  Errors and messages are identical.
    """

    def __init__(self, url: str) -> None:
        self.url = url

    def fetch(self) -> Content:
        """Fetch and return the metadata :class:`Content`."""
        return fetch_metadata(self.url)

    def transcript(self, content: Content, lang: str | None = None) -> Transcript:
        """Fetch the transcript for *content*, optionally by *lang*."""
        return fetch_transcript(content, lang)


# ── TextSource ----------------------------------------------------------------


class TextSource:
    """Wraps :func:`text_to_content` for a text block.

    *text* is the body; optional *title*, *description*, and
    *file_name* follow the same rules as :func:`text_to_content`.

    Raises :exc:`TextEmptyError` on empty/whitespace-only text.
    """

    def __init__(
        self,
        text: str,
        *,
        title: str | None = None,
        description: str | None = None,
        file_name: str | None = None,
    ) -> None:
        self.text = text
        self.title = title
        self.description = description
        self.file_name = file_name

    def fetch(self) -> tuple[Content, Transcript]:
        """Return ``(Content, Transcript)`` for this source."""
        return text_to_content(
            self.text,
            title=self.title,
            description=self.description,
            file_name=self.file_name,
        )


# ── HTTP fetch seam ----------------------------------------------------------

_MIN_TEXT_CHARS = 200  # below this → WebpageNoTextError


class _FetchedPage(NamedTuple):
    """Raw page returned by ``_fetch``."""
    status: int
    headers: dict[str, str]
    body: bytes


def _fetch(
    url: str,
    *,
    timeout: float = 30.0,
    fetch: Callable[[str], _FetchedPage] | None = None,
) -> _FetchedPage:
    """Fetch *url* and return ``(status, headers, body_bytes)``.

    *fetch* is an injectable handler for tests — when ``None``, uses
    ``urllib.request`` with a plain User-Agent and a configurable timeout.

    Raises :exc:`WebpageFetchError` on non-2xx, timeout, or DNS failure.
    """
    if fetch is not None:
        return fetch(url)

    req = Request(url, headers={"User-Agent": "skim-this/4.0"})
    try:
        response = urlopen(req, timeout=timeout)
        status = response.getcode()
        headers: dict[str, str] = dict(response.headers)
        body = response.read()
    except UrllibHTTPError as exc:
        raise WebpageFetchError(
            f"HTTP {exc.code} fetching {url}",
            status=exc.code,
            url=url,
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise WebpageFetchError(
            f"Failed to fetch {url}: {exc}",
            url=url,
        ) from exc

    return _FetchedPage(status=status, headers=headers, body=body)


# ── HTML text extractor (stdlib only) ----------------------------------------


class _TextExtractor(HTMLParser):
    """Collect visible text blocks, stripping script/style/nav/header/footer/aside."""

    _SKIP_TAGS = {"script", "style", "nav", "header", "footer", "aside"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth: int = 0
        self._blocks: list[str] = []
        self._current: list[str] = []

    # -- callback: start tag ------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ANN001
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        # <br>, <p>, <div>, <li> → line break
        if tag in ("br", "p", "div", "li", "tr"):
            self._current.append("\n")

    # -- callback: end tag ---------------------------------------------------

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in ("br", "p", "div", "li", "tr"):
            self._current.append("\n")

    # -- callback: data ------------------------------------------------------

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._current.append(data)

    # -- callback: entity / comment ------------------------------------------

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth:
            return
        self._current.append(f"&{name};")

    def handle_comment(self, data: str) -> None:
        pass  # strip comments

    def get_text_blocks(self) -> list[str]:
        """Return a list of text blocks (joined, whitespace-compressed)."""
        raw = "".join(self._current)
        # Collapse whitespace (spaces, tabs, multiple newlines → single space)
        import re
        blocks: list[str] = []
        for line in raw.splitlines():
            stripped = re.sub(r"\s+", " ", line).strip()
            if stripped:
                blocks.append(stripped)
        return blocks


def _extract_page_text(html: str) -> list[str]:
    """Parse *html* and return visible text blocks."""
    parser = _TextExtractor()
    parser.feed(html)
    return parser.get_text_blocks()


# ── HTML metadata extractor --------------------------------------------------

class _MetaExtractor(HTMLParser):
    """Extract title and thumbnail from HTML metadata (og:title, og:image, etc.).

    Priorities:
    - title: ``og:title`` → ``twitter:title`` → ``<title>`` → first ``<h1>``
    - thumbnail: ``og:image`` → ``twitter:image`` content URL
    """

    def __init__(self) -> None:
        super().__init__()
        self._og_title: str | None = None
        self._twitter_title: str | None = None
        self._og_image: str | None = None
        self._twitter_image: str | None = None
        self._page_title: str | None = None
        self._h1: str | None = None
        self._in_title: bool = False
        self._in_h1: bool = False
        self._title_buf: list[str] = []
        self._h1_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ANN001
        if tag == "title":
            self._in_title = True
            self._title_buf = []
        elif tag == "h1":
            self._in_h1 = True
            self._h1_buf = []

        if tag == "meta":
            attrs_dict = dict(attrs) if attrs else {}
            property_val = attrs_dict.get("property", "")
            name_val = attrs_dict.get("name", "")
            content_val = attrs_dict.get("content", "")

            if property_val == "og:title" and not self._og_title:
                self._og_title = content_val.strip()
            elif property_val == "og:image" and not self._og_image:
                self._og_image = content_val.strip()
            elif name_val == "twitter:title" and not self._twitter_title:
                self._twitter_title = content_val.strip()
            elif name_val == "twitter:image" and not self._twitter_image:
                self._twitter_image = content_val.strip()

        # Also check <img> with og:image or twitter:image alt (less common)
        if tag == "img":
            alt = dict(attrs).get("alt", "") if attrs else ""
            if alt and not self._og_image:
                src = dict(attrs).get("src", "") if attrs else ""
                if src:
                    self._og_image = src  # fallback

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            title_text = "".join(self._title_buf).strip()
            if title_text and not self._page_title:
                self._page_title = title_text
            self._title_buf = []
        elif tag == "h1":
            self._in_h1 = False
            h1_text = "".join(self._h1_buf).strip()
            if h1_text and not self._h1:
                self._h1 = h1_text
            self._h1_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        elif self._in_h1:
            self._h1_buf.append(data)

    def get_title(self) -> str | None:
        """Return title by priority: og:title → twitter:title → <title> → <h1>."""
        return self._og_title or self._twitter_title or self._page_title or self._h1

    def get_thumbnail_url(self) -> str | None:
        """Return thumbnail URL by priority: og:image → twitter:image."""
        return self._og_image or self._twitter_image


def _resolve_relative_url(base_url: str, relative: str) -> str:
    """Resolve a relative image URL against the page URL."""
    if not relative:
        return relative
    if relative.startswith(("http://", "https://")):
        return relative
    # Build a simple absolute URL from base + relative path
    from urllib.parse import urljoin
    return urljoin(base_url, relative)


# ── HTML <title> tag extractor (small helper) ----------------------------------


def _extract_html_title(html: str) -> str | None:
    """Return the content of the first ``<title>`` tag in *html*, or ``None``."""
    import re
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    return None


# ── Markdown title extractor --------------------------------------------------


def _extract_md_title(text: str) -> str | None:
    """Return the first line starting with ``#`` (all heading markers + whitespace stripped), or ``None``."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            # Strip ALL leading '#' characters and the following whitespace
            rest = stripped.lstrip("#").strip()
            if rest:
                return rest
    return None


# ── FileSource ------------------------------------------------------------

_FILE_ALLOWED_EXTENSIONS = {".txt", ".md", ".markdown", ".html", ".htm"}


class FileSource:
    """Read a local file by path, validate extension, and return ``(Content, Transcript)``.

    Allowed extensions: ``.txt``, ``.md``, ``.markdown``, ``.html``, ``.htm``.
    Decodes UTF-8, falling back to latin-1 on failure.

    Title rules (per extension, before falling back to the file stem):
    - ``.md`` → first line starting with ``#`` (heading marker + whitespace stripped)
    - ``.html`` / ``.htm`` → content of the first ``<title>`` tag
    - otherwise → the file's stem (name without extension)

    Raises :exc:`FileNotAllowedError` for non-allowlisted extensions,
    :exc:`FileReadError` when the file cannot be read or decoded.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def fetch(self) -> tuple[Content, Transcript]:
        """Read the file and return ``(Content, Transcript)``."""
        file_path = Path(self.path)
        extension = file_path.suffix.lower()

        if extension not in _FILE_ALLOWED_EXTENSIONS:
            raise FileNotAllowedError(
                f"File extension '{extension}' is not allowed. "
                f"Allowed extensions: {', '.join(sorted(_FILE_ALLOWED_EXTENSIONS))}",
                extension=extension,
            )

        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            raise FileReadError(f"Could not read file '{self.path}': {exc}") from exc

        # Decode: UTF-8, fall back to latin-1
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")

        # Compute title by extension
        if extension in (".md", ".markdown"):
            ext_title = _extract_md_title(text)
        elif extension in (".html", ".htm"):
            ext_title = _extract_html_title(text)
        else:
            ext_title = None  # .txt → falls through to stem

        # Build using shared builder
        return text_to_content(
            text,
            title=ext_title,
            file_name=file_path.name,
        )


# ── WebpageSource ------------------------------------------------------------

# Default minimum text size (characters) before raising WebpageNoTextError
_WEBPAGE_MIN_CHARS = _MIN_TEXT_CHARS


class WebpageSource:
    """Fetch a web page, extract text and metadata, return ``(Content, Transcript)``.

    ``source_kind="webpage"``, ``duration=0``, ``video_id=""``, ``url`` is the
    original URL.  The transcript contains extracted text blocks with zero
    timestamps.  ``thumbnail_url`` is set from ``og:image`` / ``twitter:image``
    when present.

    Raises :exc:`WebpageFetchError` on network failure,
    :exc:`WebpageNoTextError` when extracted text is too short.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout: float = 30.0,
        min_chars: int = _WEBPAGE_MIN_CHARS,
        fetch: Callable[[str], _FetchedPage] | None = None,
    ) -> None:
        self.url = url
        self.timeout = timeout
        self.min_chars = min_chars
        self._fetch_handler = fetch

    def fetch(self) -> tuple[Content, Transcript]:
        """Fetch and return ``(Content, Transcript)`` for this URL."""
        page = _fetch(self.url, timeout=self.timeout, fetch=self._fetch_handler)

        if page.status != 200:
            raise WebpageFetchError(
                f"HTTP {page.status} fetching {self.url}",
                status=page.status,
                url=self.url,
            )

        # Decode body
        charset = self._detect_charset(page.headers)
        try:
            html = page.body.decode(charset or "utf-8")
        except (LookupError, UnicodeDecodeError):
            html = page.body.decode("utf-8", errors="replace")

        # Extract text blocks
        blocks = _extract_page_text(html)
        full_text = " ".join(blocks)

        if len(full_text) < self.min_chars:
            raise WebpageNoTextError(
                f"Extracted text is too short ({len(full_text)} chars, "
                f"minimum {_WEBPAGE_MIN_CHARS} required)"
            )

        # Extract metadata (title, thumbnail)
        meta_parser = _MetaExtractor()
        meta_parser.feed(html)

        title = meta_parser.get_title() or full_text[:80]
        thumb_url = meta_parser.get_thumbnail_url()
        if thumb_url:
            thumb_url = _resolve_relative_url(self.url, thumb_url)

        content = Content(
            url=self.url,
            video_id="",
            title=title,
            description="",
            channel="",
            duration=0,
            source_kind=SOURCE_WEBPAGE,
            thumbnail_url=thumb_url,
        )

        transcript_lines = [
            TranscriptLine(start=0.0, text=block) for block in blocks
        ]
        transcript = Transcript(language="", lines=transcript_lines)

        return content, transcript

    @staticmethod
    def _detect_charset(headers: dict[str, str]) -> str | None:
        """Try to find charset from Content-Type header."""
        ct = headers.get("Content-Type", "")
        # e.g. "text/html; charset=utf-8"
        if "charset=" in ct.lower():
            import re
            m = re.search(r"charset=([\w-]+)", ct)
            if m:
                return m.group(1)
        # Check for <meta charset="..."> in decoded head
        # We can't decode without charset, so skip this — return None
        return None


# ── Public exports -----------------------------------------------------------

__all__ = [
    "SourceError",
    "FileError",
    "FileNotAllowedError",
    "FileReadError",
    "TextEmptyError",
    "WebpageError",
    "WebpageFetchError",
    "WebpageNoTextError",
    "FileSource",
    "WebpageSource",
    "YoutubeSource",
    "TextSource",
    "text_to_content",
    "_extract_html_title",
    "_extract_md_title",
]
