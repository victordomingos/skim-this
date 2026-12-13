"""32b — the web GUI's HTTP behaviour, with no server of its own.

:mod:`~skim_this.web.core` is the single place that knows how the web GUI
answers a request.  Each server (the built-in one in
:mod:`~skim_this.web.server_stdlib`, Starlette in 32c) is a thin adapter that
pulls a request off the socket, hands it to ``WebCore.handle``, and writes the
:class:`Response` back; the same contract tests run against every adapter.

``WebCore.handle(method, path, headers, body, *, port)`` checks, in this order:

1. **Host** — must be ``127.0.0.1:<port>`` or ``localhost:<port>`` (a missing
   Host fails too).  A page on *another* site can point the browser at this
   server by DNS rebinding; the browser sends the attacker's hostname in
   ``Host``, so only a request aimed at the loopback address is answered.
2. **Token** — every method but ``GET`` must carry
   ``X-Skim-Token: <token>``.  Browsers happily submit a form to any origin,
   and this server sends no CORS headers: the token (in the page's meta tag,
   sent by our own script) is what stops other sites' forms from driving the
   GUI.  Reads stay open — the page needs them and they change nothing.
3. **Routes** — ``GET /`` the page, ``GET /static/<name>`` one of the static
   files, ``GET /api/info`` the version, server name, and the current job,
   ``GET /api/settings`` and ``PUT /api/settings`` the page's saved settings,
   what they resolve to, and the choices (32d), ``GET /api/models`` the models
   of the effective provider, ``GET /api/connection-test`` (6) whether that
   provider answers — its model list and the models it has loaded, never
   loading one, ``POST /api/run`` (32e) the start of a run,
   ``GET /api/cancel/<id>`` (32e) cancellation, ``GET /api/events/<id>`` (32e)
   the event stream, ``GET /api/history`` (32i) the stored reports and
   ``GET /api/history/<key>`` (32i) one of them as the events that draw it,
   ``GET /api/storage`` (36a) the YouTube cache and report history counts,
   ``POST /api/storage/clear`` (36a) clearing one or the other.
   ``GET /api/servers`` (38b) the LLM servers running on this computer
   (LM Studio, MTPLX, Ollama and fm serve) with the models they have loaded,
   and an empty list when none is running.
   An unknown path is 404; a known path with another method is 405.

Every response carries ``Content-Security-Policy: default-src 'self'; img-src 'self' https://img.youtube.com https://i.ytimg.com;`` (a
script injected into the page cannot load remote code; YouTube image hosts are explicitly allowed for thumbnails);
``X-Content-Type-Options: nosniff`` and ``Referrer-Policy: no-referrer``;
``/api/*`` additionally carries ``Cache-Control: no-store`` and the page
and static files ``Cache-Control: no-cache``, the errors
included.  Header names
match in any case; a query string is ignored for routing.  Static names must
be plain (no ``/``, no ``\\``, no ``..``, nothing percent-encoded) and of one
of the three types — anything else is 404.
"""

from __future__ import annotations

import importlib.resources
import json
import re
import secrets
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import skim_this

_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    # 12l: the liquid lens' gradient maps (feImage in index.html) — same
    # origin, because the CSP (default-src 'self') keeps a data: URI out.
    ".svg": "image/svg+xml",
}


def _language_choices(languages: Mapping[str, str]) -> list[dict[str, str]]:
    """The form's language options: *languages* in order, deduplicated by
    name — "pt" and "pt-pt" both read "European Portuguese" and the select
    showed the same option twice (user, 2026-12-12).  The first code wins;
    the aliases stay valid codes elsewhere (validation, resolution, CLI)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for code, name in languages.items():
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({"code": code, "name": name})
    return out


@dataclass
class Response:
    """A finished HTTP response: *status*, *headers* (any case), *body*.

    When *stream* is set, the adapters iterate it instead of writing *body*.
    """

    status: int
    headers: dict[str, str]
    body: bytes = b""
    stream: object | None = None  # iterator of bytes


@dataclass
class WebCore:
    """All the HTTP behaviour of the web GUI, independent of the server.

    *token* defaults to a fresh ``secrets.token_urlsafe(16)``; *server* is the
    name ``/api/info`` reports (which adapter is serving).  *data_dir* is the
    folder of the one database (``storage.STORE_FILE``: settings, history,
    YouTube cache) — the standard data folder when ``None``; *env* is the
    mapping the ``LLM_*`` variables are read from (the process environment when
    ``None``).  Both are needed for the settings and models routes (32d); the
    32b routes ignore them.
    *cache_dir* (32e) is where the thumbnails live (the YouTube cache itself
    moved to the one database); *heartbeat* (32e) is
    the SSE idle timeout before a heartbeat ping.
    """

    token: str | None = field(default=None, kw_only=True)
    server: str = field(default="stdlib", kw_only=True)
    data_dir: str | Path | None = field(default=None, kw_only=True)
    env: Mapping[str, str] | None = field(default=None, kw_only=True)
    cache_dir: str | Path | None = field(default=None, kw_only=True)
    heartbeat: float = field(default=15.0, kw_only=True)

    def __post_init__(self) -> None:
        if self.token is None:
            self.token = secrets.token_urlsafe(16)
        from .jobs import JobManager

        self._jobs = JobManager()
        self._jobs._configure(self.data_dir, self.cache_dir,
                              dict(self.env) if self.env else None)

    # ── the one entry point every adapter calls ─────────────────────────────

    def handle(self, method: str, path: str, headers: dict[str, str],
               body: bytes, *, port: int) -> Response:
        """Answer one request: Host, then token, then the routes."""
        method = method.upper()
        lower = {k.lower(): v for k, v in headers.items()}
        route = path.split("?", 1)[0]

        # 1. Host (DNS rebinding): only a request aimed at this loopback
        #    address on this port — see the module docstring.
        if not self._host_allowed(lower.get("host", ""), port):
            return self._error(403, "forbidden host", api=route.startswith("/api"))

        # 2. Token: mutating methods must come from our own page.
        #    compare_digest: a missing header counts as the empty token.
        provided = lower.get("x-skim-token", "")
        if method != "GET" and not secrets.compare_digest(
                provided.encode("utf-8"), self.token.encode("utf-8")):
            return self._error(403, "missing or wrong token", api=route.startswith("/api"))

        # 3. Routes (the query string is ignored); /api/* keeps no-store.
        api = route.startswith("/api")
        if route == "/":
            return self._page() if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/info":
            return self._info() if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/settings":
            if method == "GET":
                return self._get_settings()
            if method == "PUT":
                return self._put_settings(body)
            return self._error(405, "method not allowed", api=api)
        if route == "/api/models":
            return self._models(path) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/connection-test":
            return self._connection_test(path) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/static" or route.startswith("/static/"):
            return self._static(route) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        # 32e: run, events, cancel routes
        if route == "/api/run":
            return self._run(body, lower) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        # 60: preview (task 10)
        if route == "/api/preview":
            return self._preview(body, lower) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        # 50: chat (follow-up question)
        if route == "/api/chat":
            return self._chat(body, lower) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        # 51: transcript translation (Área 29 — the popup's button)
        if route == "/api/translate":
            return self._translate(body, lower) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        # 60: chat sub-routes (task 11)
        if route == "/api/chat/reset":
            return self._chat_reset(body, lower) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/chat/conversation":
            return self._chat_conversation(body, lower) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/cancel":
            return self._error(405, "method not allowed", api=api)
        if route.startswith("/api/events/") and method == "GET":
            return self._events(route[len("/api/events/"):], lower)
        if route.startswith("/api/cancel/") and method == "POST":
            return self._cancel(route[len("/api/cancel/"):])
        # 32i: history routes (the exact rename/delete paths must be checked
        # before the "/api/history/" prefix below, or they 405 as entries)
        if route == "/api/history":
            return self._history(path) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/history/rename":
            return self._history_rename(body) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/history/delete":
            return self._history_delete(body) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        if route.startswith("/api/history/"):
            return self._history_entry(route[len("/api/history/"):]) if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        # 36a: storage routes
        if route == "/api/storage":
            if method == "GET":
                return self._storage()
            return self._error(405, "method not allowed", api=api)
        if route == "/api/storage/clear":
            return self._clear_storage(body) if method == "POST" \
                else self._error(405, "method not allowed", api=api)
        if route == "/api/servers":
            return self._servers() if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        # 51 chapter thumbnails: GET /api/chapter-thumb/<id>/<ts>.jpg
        if route.startswith("/api/chapter-thumb/"):
            return self._chapter_thumb(route[len("/api/chapter-thumb/"):]) \
                if method == "GET" \
                else self._error(405, "method not allowed", api=api)
        return self._error(404, "not found", api=api)

    def _chapter_thumb(self, path: str) -> Response:
        """GET /api/chapter-thumb/<id>/<ts>.jpg: serve a chapter thumbnail.

        The path is parsed as ``<video_id>/<timestamp>.jpg``.  If the thumbnail
        exists it is returned; otherwise the server tries to generate one from
        the cached video (lazy generation).  Returns 404 when no thumbnail
        exists and no video is in cache.
        """
        from pathlib import Path as _P
        from . import chapter_thumbnails as ct

        try:
            # Parse: <video_id>/<timestamp>.jpg
            parts = path.split("/")
            if len(parts) != 2:
                return self._error(404, "not found", api=True)
            video_id, ts_file = parts
            if not video_id or not ts_file.lower().endswith(".jpg"):
                return self._error(404, "not found", api=True)
            # Extract timestamp from filename like "177.jpg"
            ts_str = ts_file[:-4]  # strip .jpg
            timestamp = float(ts_str)
        except (ValueError, IndexError):
            return self._error(404, "not found", api=True)

        out = ct.thumbnail_path(video_id, timestamp, self.cache_dir)
        if out is not None and out.is_file():
            # Serve the cached file.
            try:
                body = out.read_bytes()
                return Response(200, self._headers("image/jpeg", api=True), body)
            except OSError:
                return self._error(404, "not found", api=True)

        # Lazy: try to generate from cached video.
        gen = ct.generate_thumbnail(video_id, timestamp, self.cache_dir)
        if gen is not None and gen.is_file():
            try:
                body = gen.read_bytes()
                return Response(200, self._headers("image/jpeg", api=True), body)
            except OSError:
                pass

        # Prototype (2026-12-11, option b): nothing cached — fetch a
        # low-quality copy and generate on the spot.  The first image
        # request of an old report pays for the download (a few MB);
        # failures and cooldowns stay a silent 404 (the card drops the img).
        from . import video_fetch as _vf
        if _vf.ensure_video(
                video_id,
                f"https://www.youtube.com/watch?v={video_id}",
                self.cache_dir) is not None:
            gen = ct.generate_thumbnail(video_id, timestamp, self.cache_dir)
            if gen is not None and gen.is_file():
                try:
                    body = gen.read_bytes()
                    return Response(200, self._headers("image/jpeg", api=True), body)
                except OSError:
                    pass

        return self._error(404, "not found", api=True)

    # ── the checks and the responses ────────────────────────────────────────

    @staticmethod
    def _host_allowed(host: str, port: int) -> bool:
        host, _, port_part = host.strip().lower().rpartition(":")
        return host in ("127.0.0.1", "localhost") and port_part == str(port)

    @staticmethod
    def _valid_name(name: str) -> bool:
        if not name or "/" in name or "\\" in name or ".." in name or "%" in name:
            return False
        suffix = "." + name.rsplit(".", 1)[1].lower() if "." in name else ""
        return suffix in _STATIC_TYPES

    def _static(self, route: str) -> Response:
        name = route[len("/static/"):] if route.startswith("/static/") else ""
        try:
            file = importlib.resources.files("skim_this.web") / "static" / name
            if not self._valid_name(name) or not file.is_file():
                return self._error(404, "not found")
            body = file.read_bytes()
        except OSError:
            return self._error(404, "not found")
        suffix = "." + name.rsplit(".", 1)[1].lower()
        return Response(200, self._headers(_STATIC_TYPES[suffix], cache="no-cache"), body)

    def _page(self) -> Response:
        file = importlib.resources.files("skim_this.web") / "static" / "index.html"
        body = file.read_bytes().replace(b"__SKIM_TOKEN__", self.token.encode("utf-8"))
        return Response(200, self._headers("text/html; charset=utf-8", cache="no-cache"), body)

    def _info(self) -> Response:
        current = self._jobs.current
        if current is None:
            job = None
        else:
            job = {"id": current.id, "finished": current.finished}
        body = json.dumps({"version": skim_this.__version__, "server": self.server, "job": job}).encode()
        return Response(200, self._headers("application/json", api=True), body)

    # ── the settings and the models (32d) ────────────────────────────────────

    def _get_settings(self) -> Response:
        """GET /api/settings: what the page saved, what it resolves to, whether
        an API key is set, and the provider list (each with its ``needs_key``,
        41).  A bad ``LLM_*`` variable gives ``"effective": null`` and its
        message in ``"problem"`` (still 200); the API key itself is never
        shown.  ``"automatic"`` (true when no provider, base URL or model is
        chosen, false otherwise) is included."""
        from skim_this import config
        from skim_this.sections import LETTERS, SECTIONS
        from skim_this.tasks.languages import LANGUAGES
        from skim_this.tasks.sizes import SIZES
        from . import settings

        path = settings.settings_path(self.data_dir)
        saved = settings.load(path)
        try:
            llm = settings.effective(saved, env=self.env)
        except ValueError as error:
            effective, problem = None, str(error)
        else:
            base = llm.api_base or getattr(
                settings.get_provider(llm.provider), "base_url", None)
            effective = {"provider": llm.provider, "model": llm.model,
                         "api_base": base, "max_tokens": llm.max_tokens,
                         "automatic": settings.automatic(saved, env=self.env)}
            problem = None
        key = config.env_value("LLM_API_KEY", self.env) or config.DEFAULT_API_KEY
        providers = []
        for name in settings.available_providers():
            provider = settings.get_provider(name)
            providers.append({
                "name": name,
                "base_url": getattr(provider, "base_url", None),
                "can_list_models": bool(provider.capabilities.can_list_models),
                "needs_key": provider.capabilities.needs_api_key,
            })
        return self._json(200, {
            "saved": settings.to_data(saved),
            "effective": effective,
            "problem": problem,
            "api_key": "set" if key != config.DEFAULT_API_KEY else "not set",
            "providers": providers,
            "choices": {
                # Deduplicated by name: "pt" and "pt-pt" both read "European
                # Portuguese" and the form showed the same option twice (user,
                # 2026-12-12).  The first code wins; the aliases stay valid
                # codes (validation, resolve_language_name, the CLI).
                "languages": _language_choices(LANGUAGES),
                "sizes": list(SIZES),
                "sections": [{"name": name, "letter": letter} for name, letter in zip(SECTIONS, LETTERS)],
                "analysis": ["sentiment", "tone", "rhythm", "structure", "clarity"],
            },
        })

    def _put_settings(self, body: bytes) -> Response:
        """PUT /api/settings (token-checked): parse the JSON object, validate
        it with ``from_data``, save it, and return the same body as GET.
        Not JSON or not an object: 400 ``bad request``; a bad value: 400
        ``invalid setting`` naming the field (nothing is saved)."""
        from . import settings

        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})
        try:
            updated = settings.from_data(data)
        except settings.SettingsError as error:
            return self._json(400, {"error": "invalid setting", "field": error.field})
        settings.save(settings.settings_path(self.data_dir), updated)
        return self._get_settings()

    def _models(self, path: str) -> Response:
        """GET /api/models: the models of the effective provider for the saved
        settings, with ``?provider=`` and ``?api_base=`` overrides (so the page
        can try an address before saving it).  ``path`` carries the query."""
        from . import settings

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        overrides = {
            name: values[0]
            for name, values in query.items() if values and values[0]
            and name in ("provider", "api_base")
        }
        saved = settings.load(settings.settings_path(self.data_dir))
        try:
            web = settings.from_data({**settings.to_data(saved), **overrides})
        except settings.SettingsError as error:
            return self._json(400, {"error": "invalid setting", "field": error.field})
        try:
            llm = settings.effective(web, env=self.env)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        provider = settings.get_provider(
            llm.provider, base_url=llm.api_base, api_key=llm.api_key, timeout=10)
        can_list = bool(getattr(provider, "capabilities", None)
                        and provider.capabilities.can_list_models)
        models = provider.list_models() if can_list else []
        return self._json(200, {
            "provider": llm.provider,
            "api_base": llm.api_base or getattr(provider, "base_url", None),
            "can_list_models": can_list,
            "models": models,
        })

    def _connection_test(self, path: str) -> Response:
        """GET /api/connection-test: does the provider answer (6)?

        The same resolution as ``_models`` (the ``?provider=`` and
        ``?api_base=`` overrides beat the saved settings, which beat the
        ``LLM_*`` variables).  A server provider answers ``"connected"`` from
        its model listing — ``[]`` when nothing answers, the address in
        ``"message"`` — and ``"loaded"`` from ``loaded_models`` (``None`` for
        a provider whose ``loaded_models`` is only the generic model listing,
        which cannot tell what is in memory).  A provider with no server (MLX)
        answers by its package check.  A model is never loaded.  Every answer
        is 200; the only 400s are a bad override or a bad ``LLM_*`` variable.
        """
        from . import settings

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        overrides = {
            name: values[0]
            for name, values in query.items() if values and values[0]
            and name in ("provider", "api_base")
        }
        saved = settings.load(settings.settings_path(self.data_dir))
        try:
            web = settings.from_data({**settings.to_data(saved), **overrides})
        except settings.SettingsError as error:
            return self._json(400, {"error": "invalid setting", "field": error.field})
        try:
            llm = settings.effective(web, env=self.env)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        provider = settings.get_provider(
            llm.provider, base_url=llm.api_base, api_key=llm.api_key, timeout=10)
        base = llm.api_base or getattr(provider, "base_url", None)
        if not provider.capabilities.has_server:
            installed = provider.is_available()
            return self._json(200, {
                "connected": installed,
                "provider": llm.provider,
                "api_base": None,
                "models": [],
                "loaded": None,
                "message": f"no server — the {llm.provider} package is "
                           + ("installed" if installed else "not installed"),
            })
        models = provider.list_models()
        if not models:
            return self._json(200, {
                "connected": False,
                "provider": llm.provider,
                "api_base": base,
                "models": [],
                "loaded": None,
                "message": f"cannot reach the server at {base}",
            })
        return self._json(200, {
            "connected": True,
            "provider": llm.provider,
            "api_base": base,
            "models": models,
            "loaded": self._loaded(provider),
            "message": None,
        })

    @staticmethod
    def _loaded(provider: Any) -> list[str] | None:
        """The models *provider* has in memory, or ``None`` when it cannot say.

        ``loaded_models`` exists on every provider with a server, but the
        generic one (a plain ``/models`` listing) cannot tell what is loaded,
        so it counts as ``None``; only a provider that overrides it with a
        native endpoint reports anything.  A 5 s timeout keeps the answer
        prompt; any failure is ``None``.
        """
        from skim_this.llm.providers.openai_compatible import (
            OpenAiCompatibleProvider,
        )

        method = getattr(type(provider), "loaded_models", None)
        if method is None or method is OpenAiCompatibleProvider.loaded_models:
            return None
        try:
            return provider.loaded_models(timeout=5.0)
        except Exception:
            return None

    # ── response helpers (so every error looks the same) ────────────────────

    def _headers(self, content_type: str, *, api: bool = False,
                  cache: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": content_type,
            "Content-Security-Policy": "default-src 'self'; img-src 'self' https://img.youtube.com https://i.ytimg.com; style-src 'self' 'unsafe-inline';",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        if api:  # every /api/* response, the errors included
            headers["Cache-Control"] = "no-store"
        elif cache:  # 14b: the page and the static code must never go stale
            headers["Cache-Control"] = cache
        return headers

    def _error(self, status: int, message: str, *, api: bool = False) -> Response:
        return Response(status, self._headers("application/json", api=api),
                        json.dumps({"error": message}).encode())

    def _json(self, status: int, payload: Mapping[str, object]) -> Response:
        """A JSON response with the ``/api/*`` headers (no-store included)."""
        return Response(status, self._headers("application/json", api=True),
                        json.dumps(payload).encode())

    def too_large(self) -> Response:
        """413 for a request body over the limit (the adapters enforce it)."""
        return self._error(413, "request too large")

    def bad_request(self) -> Response:
        """400 for a request the server cannot read (the adapters enforce it)."""
        return self._error(400, "bad request")

    # ── 32e: run, events, cancel ───────────────────────────────────────────────

    def _youtube_url(self, url: str) -> bool:
        """Check whether *url* is a valid YouTube URL."""
        from skim_this.youtube import parse_video_id

        try:
            parse_video_id(url)
            return True
        except Exception:
            return False

    def _valid_url(self, url: str) -> bool:
        """Check whether *url* is a valid http(s) URL (any host)."""
        from urllib.parse import urlparse
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)

    def _last_event_id(self, lower: dict) -> str | None:
        """Extract the Last-Event-ID header (case-insensitive)."""
        return lower.get("last-event-id")

    def _run(self, body: bytes, lower: dict) -> Response:
        """POST /api/run: parse the JSON, validate, start a job, return 202.

        Accepts optional ``"source"`` in the body: absent or ``"youtube"``
        uses today's behavior (a YouTube URL is required).  When
        ``"source"`` is ``"text"``, *text* is required (non-empty after
        stripping), *title*/*file_name* optional, *url* must be absent.
        When ``"source"`` is ``"webpage"``, the body contains *url* —
        validation accepts any http(s) URL (not just YouTube).
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        # Determine source type (task 10).
        source = data.get("source", "youtube")  # default: youtube

        # Resume (a report_key, e.g. "Request Chapter Summaries"): the stored
        # report supplies the url, so the body may omit it (the client sends
        # only the key and the sections to compute).
        report_key = data.get("report_key")
        report_key = report_key.strip() if isinstance(report_key, str) else ""

        url: str | None = None  # For youtube/webpage
        text: str | None = None  # For text

        if report_key:
            # A resume: no url required; run_summary resolves it from the
            # stored report (the source is forced to youtube for the lookup).
            source = "youtube"
        elif source == "youtube":
            url = data.get("url")
            if not self._youtube_url(str(url) if url else ""):
                return self._json(400, {"error": "invalid url"})
        elif source == "text":
            # text → text required (non-empty after strip), url must be absent
            text_val = data.get("text")
            if not text_val or not str(text_val).strip():
                return self._json(400, {"error": "missing or empty 'text'"})
            text = str(text_val).strip()
            if data.get("url") is not None:
                return self._json(400, {"error": "'url' must not be present for text source"})
        elif source == "webpage":
            # webpage → url required (any http(s) URL)
            url = data.get("url")
            if not url or not self._valid_url(str(url)):
                return self._json(400, {"error": "invalid url"})
        else:
            return self._json(400, {"error": f"unknown source: {source}"})

        # Load saved settings for defaults
        from .jobs import RunSpec
        from .settings import load as settings_load, settings_path as _settings_path

        saved = settings_load(_settings_path(self.data_dir))

        # Validate each optional field; missing → saved default
        try:
            sections = self._validate_sections(data.get("sections"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "sections"})
        try:
            size = self._validate_size(data.get("size"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "size"})
        try:
            lang = self._validate_lang(data.get("lang"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "lang"})
        try:
            think = self._validate_think(data.get("think"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "think"})
        try:
            questions = self._validate_questions(data.get("questions"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "questions"})
        try:
            analysis = self._validate_analysis(data.get("analysis"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "analysis"})
        try:
            refresh = self._validate_refresh(data.get("refresh"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "refresh"})
        try:
            refresh_report = self._validate_refresh(data.get("refresh_report"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "refresh_report"})
        try:
            refresh_source = self._validate_refresh(data.get("refresh_source"))
        except ValueError:
            return self._json(400, {"error": "invalid setting", "field": "refresh_source"})

        # The legacy "refresh" is an alias of both new flags: when a flag is
        # not given explicitly, it falls back to the legacy value.
        refresh_report = refresh_report if "refresh_report" in data else refresh
        refresh_source = refresh_source if "refresh_source" in data else refresh

        # Build the spec (body overrides saved settings).
        # For text source, url is "text:"; a resume leaves it empty (the stored
        # report's url is used).
        actual_url = url if url else ("text:" if text is not None else "")

        spec = RunSpec(
            url=actual_url,
            sections=sections if data.get("sections") is not None else saved.sections,
            lang=lang if "lang" in data else saved.lang,
            size=size if "size" in data else saved.size,
            questions=tuple(questions) if questions else (),
            analysis=tuple(analysis) if analysis else (),
            think=think if "think" in data else saved.think,
            refresh=refresh,
            refresh_report=refresh_report,
            refresh_source=refresh_source,
            source=source,
            report_key=report_key,
        )

        # For text source, inject a text marker so the pipeline handles it.
        if text is not None:
            spec._text = text  # type: ignore[attr-defined]

        # Canonical request: GUI asks for the same thing as the CLI
        final_sections = list(spec.sections)
        final_analysis = spec.analysis

        # "questions" among sections with no questions → 400
        if "questions" in final_sections and not spec.questions:
            return self._json(400, {"error": "invalid setting", "field": "questions"})

        # No analysis field and "analysis" among sections → the dimensions
        if data.get("analysis") is None and "analysis" in final_sections:
            final_analysis = ("sentiment", "tone", "rhythm", "structure", "clarity")

        # With dimensions, "analysis" in sections exactly once (add at end when missing)
        if final_analysis:
            if "analysis" not in final_sections:
                final_sections.append("analysis")
            seen: set[str] = set()
            unique_sections: list[str] = []
            for s in final_sections:
                if s not in seen:
                    seen.add(s)
                    unique_sections.append(s)
            final_sections = tuple(unique_sections)
        else:
            final_sections = tuple(final_sections)

        canonical_spec = RunSpec(
            url=spec.url,
            sections=final_sections,
            lang=spec.lang,
            size=spec.size,
            questions=spec.questions,
            analysis=tuple(final_analysis),
            think=spec.think,
            refresh=spec.refresh,
            refresh_report=spec.refresh_report,
            refresh_source=spec.refresh_source,
            source=spec.source,
            report_key=spec.report_key,
        )

        # For text source, copy the text marker.
        if text is not None:
            canonical_spec._text = text  # type: ignore[attr-defined]

        # Start the job
        from .jobs import Busy

        try:
            job = self._jobs.start(canonical_spec)
        except Busy as exc:
            return self._json(409, {"error": "busy", "job": exc.job_id})

        return self._json(202, {"job": job.id})

    def _chat(self, body: bytes, lower: dict) -> Response:
        """POST /api/chat: start a chat (follow-up question) job, return 202.

        Accepts ``video_id`` (legacy: finds the report by video ID) or
        ``report_key`` (task 11: uses the full history key and loads
        the conversation file).  Either ``question`` is required (when
        using ``video_id``) or the ``report_key`` with the question is
        sent.

        Free-form chat: when neither ``video_id`` nor ``report_key`` is
        provided, the body may include ``"conversation"`` (a list of
        ``{"role":"user"|"assistant","text":...}`` dicts).  The first
        question in the conversation triggers title generation and
        persistence to history.
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        video_id = data.get("video_id")
        report_key = data.get("report_key")  # task 11: "" means not-provided, None means not-in-body
        question = data.get("question", "")
        chapter_index = data.get("chapter_index")
        lang = data.get("lang")
        conversation = data.get("conversation")  # free-form chat

        # task 11: report_key → find report from history store
        # Treat None (not sent in body) as "not provided"; treat "" (explicitly sent)
        # as "use video_id branch instead" (for text/webpage sources).
        if report_key is not None and report_key != "":
            # Look up the report by its full history key (kind:sha256).
            # Entries are stored with the full key, not the stripped hash.
            from skim_this.service import open_history
            store = open_history(self.data_dir)
            entry = store.entry(report_key)
            report = store.get(report_key)
            if entry is None or report is None:
                return self._json(404, {"error": "report not found"})
            video_id = entry.video_id  # use the report's video_id
        elif not video_id and not conversation:
            return self._json(400, {"error": "missing video_id, report_key or conversation"})
        elif not video_id and not question and not conversation:
            return self._json(400, {"error": "missing question or conversation"})

        from .jobs import ChatSpec, Busy

        # Free-form session key: the page holds it stable across the
        # session's questions so the entry saves in place at every
        # question (2026-12-12).  Only "chat:" keys are honoured — anything
        # else falls back to the legacy first-question save.
        chat_session = str(data.get("chat_session") or "")
        if not chat_session.startswith("chat:"):
            chat_session = ""

        spec = ChatSpec(
            video_id=video_id or "",
            report_key=report_key or "",  # task 11: save for conversation persistence
            question=question,
            lang=lang,
            chapter_index=chapter_index,
            conversation=conversation if isinstance(conversation, list) else None,
            chat_session=chat_session,
        )

        try:
            job = self._jobs.start(spec)
        except Busy as exc:
            return self._json(409, {"error": "busy", "job": exc.job_id})

        return self._json(202, {"job": job.id})

    def _translate(self, body: bytes, lower: dict) -> Response:
        """POST /api/translate: the translation job (Área 29).

        Body: ``{"report_key": "...", "what": "transcript"|"description"}``
        (``what`` defaults to ``"transcript"``).  Starts the job — 202 with
        the job id (the popup follows its own EventSource) — 404 when no
        report exists under the key, 409 while another job runs.
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        report_key = str(data.get("report_key") or "")
        if not report_key:
            return self._json(400, {"error": "missing report_key"})
        what = str(data.get("what") or "transcript")
        if what not in ("transcript", "description"):
            return self._json(400, {"error": "bad request"})

        from skim_this.service import open_history
        store = open_history(self.data_dir)
        if store.entry(report_key) is None:
            return self._json(404, {"error": "report not found"})

        from .jobs import Busy, TranslateSpec
        try:
            job = self._jobs.start(TranslateSpec(report_key=report_key, what=what))
        except Busy as exc:
            return self._json(409, {"error": "busy", "job": exc.job_id})
        return self._json(202, {"job": job.id})

    def _chat_reset(self, body: bytes, lower: dict) -> Response:
        """POST /api/chat/reset: clear the conversation history for *report_key*.

        Body: ``{"report_key": "..."}``.  Returns 200 with ``{"ok": true}``
        on success, 404 when no report exists.
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        report_key = data.get("report_key", "")
        if not report_key:
            return self._json(400, {"error": "missing report_key"})

        from skim_this.service import open_history

        store = open_history(self.data_dir)
        entry = store.entry(report_key)
        # Backward compat: try stripping the kind prefix.
        if entry is None and ":" in report_key:
            hash_part = report_key.rsplit(":", 1)[1]
            entry = store.entry(hash_part)
        if entry is None:
            return self._json(404, {"error": "not found"})

        report = store.get(entry.key)
        if report is None:
            return self._json(404, {"error": "not found"})

        # Clear conversation_history on the report.
        report.conversation_history = None
        store.put(entry.key, report, provider=entry.provider, model=entry.model,
                  sections=entry.sections, url=entry.url, lang=entry.lang, size=entry.size,
                  questions=entry.questions, refresh=entry.refresh, think=entry.think,
                  output_language=entry.output_language)
        return self._json(200, {"ok": True})

    def _chat_conversation(self, body: bytes, lower: dict) -> Response:
        """GET /api/chat/conversation: return the conversation history for
        *report_key* from the stored report.

        Body: ``{"report_key": "..."}``.  Returns 200 JSON with the
        list of conversation pairs, or 404 when none exists.
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        report_key = data.get("report_key", "")
        if not report_key:
            return self._json(400, {"error": "missing report_key"})

        from skim_this.service import open_history

        store = open_history(self.data_dir)
        entry = store.entry(report_key)
        # Backward compat: try stripping the kind prefix.
        if entry is None and ":" in report_key:
            hash_part = report_key.rsplit(":", 1)[1]
            entry = store.entry(hash_part)
        if entry is None:
            return self._json(404, {"error": "not found"})

        report = store.get(entry.key)
        if report is None:
            return self._json(404, {"error": "not found"})

        return self._json(200, {"conversation": report.conversation_history or []})

    def _events(self, job_id: str, lower: dict) -> Response:
        """GET /api/events/<id>: SSE stream for a job."""
        from .jobs import Job

        job = self._jobs.get(job_id)
        if job is None:
            return self._json(404, {"error": "not found"})

        # Read Last-Event-ID from headers
        last_id_str = self._last_event_id(lower)

        if last_id_str is not None:
            try:
                last_id = int(last_id_str)
            except (ValueError, TypeError):
                last_id = -1
        else:
            last_id = -1

        # 204 when the job is finished and Last-Event-ID is the last event id
        events_list = job.events
        if job.finished and last_id >= len(events_list) - 1:
            return Response(204, self._sse_headers(), b"")

        # Build the SSE stream
        stream = self._event_stream(job, last_id)
        return Response(200, self._sse_headers(), stream=stream)

    def _cancel(self, job_id: str) -> Response:
        """POST /api/cancel/<id>: cancel a running job."""
        if not self._jobs.cancel(job_id):
            return self._json(404, {"error": "not found"})
        return self._json(202, {"job": job_id})

    # ── 60: preview (task 10) ──────────────────────────────────────────────

    _PREVIEW_MAX_CHARS = 300  # max excerpt length
    _PREVIEW_LRU_MAX = 10  # max entries in page preview cache

    def _preview(self, body: bytes, lower: dict) -> Response:
        """POST /api/preview: fetch a web page and return a preview.

        Body: ``{"url": "..."}`` (http(s) URL).  Returns 200 JSON with
        ``{title, thumbnail_url, excerpt}`` where *excerpt* is the first
        ≤300 characters of extracted text (trimmed at a word boundary).
        Unknown/fetch failure → 400 with the source's own message.

        Pages are cached in a process-local LRU (≤10 entries, 5-minute
        TTL) so that a subsequent run with the same URL reuses the
        fetch.
        """
        from urllib.parse import urlparse

        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        url = data.get("url")
        if not url or not self._valid_url(str(url)):
            return self._json(400, {"error": "invalid url"})
        url = str(url)

        # LRU cache lookup (simple dict-based cache).
        from hashlib import sha256
        cache_key = sha256(url.encode("utf-8")).hexdigest()
        now = __import__("time").time()
        cache = getattr(self, "_preview_cache", None)
        if cache is None:
            cache = {}
            self._preview_cache = cache

        if cache_key in cache:
            entry = cache[cache_key]
            if now - entry["_ts"] < 300:  # 5-minute TTL
                result = entry["_result"]
                return self._json(200, result)
            else:
                del cache[cache_key]

        # Fetch and extract.
        from skim_this.sources import WebpageSource, WebpageFetchError, WebpageNoTextError

        try:
            content, transcript = WebpageSource(url).fetch()
        except WebpageFetchError:
            return self._json(400, {"error": "fetch failed"})
        except WebpageNoTextError:
            return self._json(400, {"error": "no text found"})

        # Build excerpt: first ≤300 chars, trimmed at word boundary.
        full_text = transcript.text if transcript else ""
        if len(full_text) <= self._PREVIEW_MAX_CHARS:
            excerpt = full_text
        else:
            # Find the last space before the limit.
            cut = full_text[: self._PREVIEW_MAX_CHARS]
            space = cut.rfind(" ")
            excerpt = cut[:space] if space > 0 else cut

        result = {
            "title": content.title,
            "thumbnail_url": content.thumbnail_url,
            "excerpt": excerpt,
        }

        # Store in LRU (evict oldest if full).
        if len(cache) >= self._PREVIEW_LRU_MAX:
            # Evict the oldest entry.
            oldest_key = min(cache, key=lambda k: cache[k]["_ts"])
            del cache[oldest_key]
        cache[cache_key] = {"_ts": now, "_result": result}

        return self._json(200, result)

    # ── 36a: storage (counts + clear) ────────────────────────────────────────

    def _storage_counts(self) -> dict:
        """The counts the ``GET /api/storage`` route returns."""
        from skim_this.service import open_cache, open_history

        cache = open_cache(self.data_dir)
        history = open_history(self.data_dir)
        videos, transcripts = cache.counts()
        return {
            "cache": {"videos": videos, "transcripts": transcripts},
            "history": {"reports": history.count()},
        }

    def _storage(self) -> Response:
        """GET /api/storage: the YouTube cache and report history counts."""
        return self._json(200, self._storage_counts())

    def _clear_storage(self, body: bytes) -> Response:
        """POST /api/storage/clear (token-checked): parse the JSON object,
        accept ``{"what": "cache"}`` or ``{"what": "history"}``, clear that
        one, and return the counts.  Not JSON, not an object, or another
        ``what``: 400 ``bad request``.  While a run is going: 409."""
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})
        what = data.get("what")
        if what not in ("cache", "history"):
            return self._json(400, {"error": "bad request"})

        # Busy check (same as _run: only while a job is not finished)
        current = self._jobs.current
        if current is not None and not current.finished:
            return self._json(409, {"error": "busy", "job": current.id})

        # Clear the asked one
        if what == "cache":
            from skim_this.service import open_cache

            open_cache(self.data_dir).clear()
        else:
            from skim_this.service import open_history

            open_history(self.data_dir).clear()

        return self._json(200, self._storage_counts())

    # ── 38b: running servers ──────────────────────────────────────────────────

    def _servers(self) -> Response:
        """GET /api/servers: the servers running on this computer with the
        models they have loaded (LM Studio, MTPLX and Ollama; on macOS 27 or
        later, ``fm serve`` too — 41).  ``running_servers``
        is imported from :mod:`skim_this.llm.discover` here, at the call, so a
        test may patch that module (each ``/v1/models`` probe has a one-second
        timeout, so the answer stays fast when nothing is running)."""
        from skim_this.llm.discover import running_servers

        servers = [
            {"provider": s.provider, "label": s.label,
             "base_url": s.base_url, "loaded": list(s.loaded)}
            for s in running_servers(macos="auto")
        ]
        return self._json(200, {"servers": servers})

    # ── 32i: history ──────────────────────────────────────────────────────────

    def _history(self, path: str) -> Response:
        """GET /api/history: the stored reports, newest first, with the entry
        fields the GUI list shows.  ``?limit=`` 1–500 (a whole number), 50 when
        absent; a blank, non-numeric or out-of-range value → 400 ``invalid
        setting`` naming ``limit``.  The history is the one the CLI uses
        (``open_history`` of the data folder)."""
        from skim_this.service import open_history

        query = urllib.parse.parse_qs(
            urllib.parse.urlsplit(path).query, keep_blank_values=True)
        raw = query.get("limit", [None])[0]
        if raw is None:
            limit = 50
        elif not re.fullmatch(r"[0-9]+", raw) or not 1 <= int(raw) <= 500:
            return self._json(400, {"error": "invalid setting", "field": "limit"})
        else:
            limit = int(raw)
        entries = open_history(self.data_dir).entries(limit=limit)
        return self._json(200, {
            "entries": [
                {
                    "key": e.key,
                    "video_id": e.video_id,
                    "title": e.title,
                    "channel": e.channel,
                    "created_at": e.created_at,
                    "provider": e.provider,
                    "model": e.model,
                    "sections": list(e.sections),
                    "url": e.url,
                    "lang": e.lang,
                    "size": e.size,
                    "questions": list(e.questions),
                    "refresh": e.refresh,
                    "think": e.think,
                    "output_language": e.output_language,
                    "source": e.source,
                    "data": e.data,
                }
                for e in entries
            ],
        })

    def _history_entry(self, key: str) -> Response:
        """GET /api/history/<key>: one stored report as the two events a
        history hit sends during a run (``history``, then ``done`` with
        ``from_history``), so the page draws it with view.js.

        Accepts both the old bare 64-hex-digit key (for backward
        compatibility with reports stored before task 06) and the new
        ``kind:<hash>`` shape (task 06, source-kind prefix + SHA-256).
        A key that is not stored (or cannot be read back) → 404.

        Chat entries (``chat:<hash>``) return the conversation history
        instead of a report.
        """
        import re as _re
        # Report keys: the bare 64-hex shape and "kind:<sha256>".  Chat
        # keys: "chat:" plus the session key the page holds — either the
        # 64-hex shape from generate_chat_key or a page-generated id
        # (2026-12-12: a base36 session key 404'd here, and clicking its
        # history item left the form — "Paste a link and press Summarize."
        # — on screen).
        if not (_re.fullmatch(r"[0-9a-f]{64}", key) or
                _re.fullmatch(r"[a-zA-Z]+:[0-9a-f]{64}", key) or
                _re.fullmatch(r"chat:[0-9A-Za-z_-]{4,128}", key)):
            return self._json(404, {"error": "not found"})
        from skim_this.service import open_history
        from . import events

        store = open_history(self.data_dir)
        entry = store.entry(key)
        if entry is None:
            return self._json(404, {"error": "not found"})

        # Chat entry: return conversation data.
        if key.startswith("chat:"):
            conversation = store.conversation(key)
            if conversation is None:
                return self._json(404, {"error": "not found"})
            # Build a minimal dict for the chat entry.
            chat_data = {
                "type": "chat",
                "key": key,
                "title": entry.title,
                "created_at": entry.created_at,
                "model": entry.model,
                "conversation": conversation,
            }
            return self._json(200, {
                "events": [events.history(entry)],
                "report": chat_data,
            })

        report = store.get(key)
        if entry is None or report is None:
            return self._json(404, {"error": "not found"})
        return self._json(200, {
            "events": [events.history(entry),
                        events.done(report, model=entry.model, from_history=True,
                                    lang=getattr(entry, "lang", None),
                                    report_key=key)],
            "report": report.to_dict(),
        })

    def _history_rename(self, body: bytes) -> Response:
        """POST /api/history/rename: rename stored reports.

        Body: ``{"keys": [<key>, …], "title": "New name"}``.  For each
        key, reads the existing row's ``data`` JSON, adds ``"_user_title"``
        to it, and writes it back.  Returns ``{"ok": true, "count": N}``.

        Works for both report entries (which use ``Report._replace``) and
        chat entries (which store metadata in the ``data`` JSON column).
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        keys = data.get("keys")
        title = data.get("title")
        if not isinstance(keys, list):
            return self._json(400, {"error": "bad request"})
        if not isinstance(title, str):
            return self._json(400, {"error": "bad request"})

        from skim_this.service import open_history
        store = open_history(self.data_dir)
        count = 0
        for key in keys:
            try:
                entry = store.entry(key)
                if entry is None:
                    continue
                # Check if this is a chat entry (source_kind in data).
                is_chat = False
                if entry.data and isinstance(entry.data, dict):
                    is_chat = entry.data.get("source_kind") == "chat"

                if is_chat:
                    # Chat entry: update title column and data JSON directly.
                    self._rename_chat_entry(store, key, title)
                else:
                    # Report entry: use existing logic.
                    existing_report = store.get(key)
                    if existing_report is None:
                        continue
                    report_data = getattr(existing_report, "data", None)
                    if not isinstance(report_data, dict):
                        report_data = {}
                    report_data["_user_title"] = title
                    # Write back: update the data column
                    store.put(existing_report._replace(data=report_data))
                count += 1
            except Exception:
                return self._json(500, {"error": "storage error"})
        return self._json(200, {"ok": True, "count": count})

    def _rename_chat_entry(self, store, key, title):
        """Rename a chat entry: update title column and data JSON.

        For chat entries the metadata lives in the ``data`` JSON column
        rather than on a ``Report`` object.
        """
        import sqlite3 as _sqlite3

        try:
            conn = store._open_for_write()
            if conn is None:
                return
            try:
                # Read existing data JSON.
                row = conn.execute(
                    "SELECT data FROM reports WHERE key = ?", (key,)
                ).fetchone()
                if row is None:
                    return
                data = json.loads(row[0]) if row[0] else {}
                if not isinstance(data, dict):
                    data = {}
                data["_user_title"] = title
                data["title"] = title
                conn.execute(
                    "UPDATE reports SET title = ?, data = ? WHERE key = ?",
                    (title, json.dumps(data, ensure_ascii=False), key),
                )
                conn.commit()
            finally:
                conn.close()
        except (_sqlite3.Error, OSError, json.JSONDecodeError):
            pass

    def _history_delete(self, body: bytes) -> Response:
        """POST /api/history/delete: delete stored reports by key.

        Body: ``{"keys": [<key>, …]}``.  Returns ``{"ok": true, "count": N}``.
        """
        try:
            data = json.loads(body)
        except ValueError:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict):
            return self._json(400, {"error": "bad request"})

        keys = data.get("keys")
        if not isinstance(keys, list):
            return self._json(400, {"error": "bad request"})

        from skim_this.service import open_history
        store = open_history(self.data_dir)
        count = 0
        for key in keys:
            try:
                # delete() returns nothing: a key counts as deleted when the
                # entry existed before the call (entry() is also the check
                # rename uses, so a corrupted row is a miss here too).
                if store.entry(key) is None:
                    continue
                store.delete(key)
                count += 1
            except Exception:
                return self._json(500, {"error": "storage error"})
        return self._json(200, {"ok": True, "count": count})

    def _validate_sections(self, value: object) -> tuple[str, ...]:
        from .settings import from_data

        if value is None:
            return ("summary", "keypoints")
        try:
            ws = from_data({"sections": value})
            return ws.sections
        except Exception:
            raise ValueError()

    def _validate_size(self, value: object) -> str:
        from .settings import SIZES

        if value is None:
            return "l"
        if not isinstance(value, str):
            raise ValueError()
        s = value.strip().lower()
        if s not in SIZES:
            raise ValueError()
        return s

    def _validate_lang(self, value: object) -> str | None:
        from skim_this.api import LANGUAGES

        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError()
        c = value.strip().lower()
        if c not in LANGUAGES:
            raise ValueError()
        return c

    def _validate_think(self, value: object) -> bool:
        if value is None:
            return False
        if not isinstance(value, bool):
            raise ValueError()
        return value

    def _validate_questions(self, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError()
        if not value:
            raise ValueError()
        if len(value) > 10:
            raise ValueError()
        for q in value:
            if not isinstance(q, str) or q.strip() == "":
                raise ValueError()
        return [q.strip() for q in value]

    def _validate_analysis(self, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError()
        if not value:
            raise ValueError()
        valid = {"sentiment", "tone", "rhythm", "structure", "clarity", "all"}
        for v in value:
            if not isinstance(v, str) or v not in valid:
                raise ValueError()
        # "all" expands to the five
        if "all" in value and len(value) > 1:
            raise ValueError()
        if value == ["all"]:
            return ["sentiment", "tone", "rhythm", "structure", "clarity"]
        return value

    def _validate_refresh(self, value: object) -> bool:
        if value is None:
            return False
        if not isinstance(value, bool):
            raise ValueError()
        return value

    def _sse_headers(self) -> dict[str, str]:
        return {
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' https://img.youtube.com https://i.ytimg.com; style-src 'self' 'unsafe-inline';",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }

    def _event_stream(self, job: Job, last_id: int):
        """Yield SSE chunks for a job, waiting on the condition."""
        from . import events
        last_delivered = last_id
        while True:
            with job._cond:
                next_idx = last_delivered + 1
                while next_idx >= len(job._events):
                    if job._finished:
                        return
                    job._cond.wait(timeout=self.heartbeat)
                    if next_idx >= len(job._events):
                        yield events.HEARTBEAT
                        continue
                event = job._events[next_idx]
                last_delivered = next_idx
            yield events.sse(next_idx, event)
            if event.get("type") in events.TERMINAL:
                return
