"""32c — Starlette + uvicorn: the recommended server for ``skim-this-serve``.

``make_app`` builds a Starlette app with one catch-all route for
GET/POST/PUT/DELETE: every request is passed, with the raw path (plus
``?query`` when there is one, so the static-file checks see the same thing
the built-in server sees) and the bound port, to ``WebCore.handle``; the
``Response`` is written back unchanged.  Before the body is read, a
``Content-Length`` that is not a whole number of 0 or more gets the core's
400 and one over 1 MiB its 413 (the connection is closed, like in the
built-in server, so an unread body cannot break the next request).

``make_server`` returns the same interface as the built-in
``ThreadingHTTPServer`` (``server_address``, ``serve_forever()``,
``shutdown()``, ``server_close()``), so :func:`skim_this.web.serve` does not
know which adapter it runs: the socket is bound in ``make_server`` (a port in
use raises ``OSError`` there), and ``serve_forever`` runs the app with
uvicorn on that socket.  Only ``127.0.0.1`` and ``localhost`` are accepted
as *host*.

This is the only module that imports Starlette and uvicorn — at its top, so
the package imports fine without them: :func:`skim_this.web.serve` imports
this module only when the Starlette server is chosen.
"""

from __future__ import annotations

import socket
import threading

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response as StarletteResponse
from starlette.responses import StreamingResponse as StarletteStreamingResponse
from starlette.routing import Route

from .core import WebCore

_MAX_BODY = 1024 * 1024  # 1 MiB
_LOCAL_HOSTS = ("127.0.0.1", "localhost")


def _content_length(value: str | None) -> int | None:
    """The request body length in bytes, or None if it is not a whole number of 0 or more."""
    if value is None:
        return 0
    if not value.isascii() or not value.isdigit():
        return None
    return int(value)


def _wire_path(scope: dict) -> str:
    """The path as received on the wire (percent-encoding and all), with ``?query``."""
    raw = scope.get("raw_path")
    path = bytes(raw).decode("latin-1") if isinstance(raw, (bytes, bytearray)) else str(scope.get("path", ""))
    query = scope.get("raw_query") or scope.get("query_string") or b""
    if query:
        path += "?" + bytes(query).decode("latin-1")
    return path


def make_app(core: WebCore, *, port: int) -> Starlette:
    """A Starlette app that answers every request through *core* at *port*."""

    async def handler(request: Request) -> StarletteResponse:
        length = _content_length(request.headers.get("content-length"))
        if length is None:  # answer before reading the body
            response = core.bad_request()
        elif length > _MAX_BODY:
            response = core.too_large()
        else:
            body = await request.body() if length else b""
            response = core.handle(request.method, _wire_path(request.scope),
                                   dict(request.headers), body, port=port)
        headers = dict(response.headers)
        if response.status in (400, 413):
            headers["Connection"] = "close"  # an unread body would break keep-alive
        stream = getattr(response, "stream", None)
        if stream is not None:
            return StarletteStreamingResponse(content=stream, status_code=response.status,
                                              headers=headers)
        return StarletteResponse(status_code=response.status, content=response.body,
                                 headers=headers)

    route = Route("/{path:path}", handler, methods=["GET", "POST", "PUT", "DELETE"])
    return Starlette(routes=[route])


class _UvicornServer:
    """The ``ThreadingHTTPServer`` interface, running the app with uvicorn."""

    def __init__(self, core: WebCore, *, sock: socket.socket) -> None:
        self.server_address = sock.getsockname()
        self._sock = sock
        app = make_app(core, port=sock.getsockname()[1])
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
        self._thread: threading.Thread | None = None

    def serve_forever(self, poll_interval: float = 0.1, **kwargs: object) -> None:
        self._thread = threading.current_thread()
        try:
            self._server.run(sockets=[self._sock])
        finally:
            self._thread = None

    def shutdown(self) -> None:
        self._server.should_exit = True
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()

    def server_close(self) -> None:
        self._sock.close()


def make_server(core: WebCore, *, host: str = "127.0.0.1", port: int = 0) -> _UvicornServer:
    """A uvicorn server bound to the loopback, serving *core*."""
    if host not in _LOCAL_HOSTS:
        raise ValueError(
            f"the Starlette server only listens on this computer "
            f"({host!r} is not 127.0.0.1 or localhost)")
    return _UvicornServer(core, sock=socket.create_server((host, port)))
