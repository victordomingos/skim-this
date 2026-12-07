"""32b — the built-in HTTP server: a thin adapter over the core.

``make_server`` wraps :class:`~skim_this.web.core.WebCore` in a
``ThreadingHTTPServer`` (daemon threads, HTTP/1.1, no request logging).  The
built-in server never listens on the network: any *host* but ``127.0.0.1`` and
``localhost`` raises ``ValueError``.  Each GET/POST/PUT/DELETE request is read
by its ``Content-Length`` (a body over 1 MiB gets 413 without being read, and
the connection is closed; a length that is not a whole number of 0 or more
gets 400 ``{"error": "bad request"}`` and the connection is closed) and
passed, with the bound port, to ``WebCore.handle``; the ``Response`` is
written back with its ``Content-Length``.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Response, WebCore

_MAX_BODY = 1024 * 1024  # 1 MiB
_LOCAL_HOSTS = ("127.0.0.1", "localhost")


def _content_length(value: str | None) -> int | None:
    """The request body length in bytes, or None if it is not a whole number of 0 or more."""
    if value is None:
        return 0
    if not value.isascii() or not value.isdigit():
        return None
    return int(value)


def make_server(core: WebCore, *, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """A threaded HTTP server bound to the loopback, serving *core*."""
    if host not in _LOCAL_HOSTS:
        raise ValueError(
            f"the built-in server only listens on this computer "
            f"({host!r} is not 127.0.0.1 or localhost)")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "skim-this"

        def _dispatch(self, method: str) -> None:
            length = _content_length(self.headers.get("Content-Length"))
            if length is None:  # a length that is not a whole number of 0 or more
                self._write(core.bad_request(), close=True)
                return
            if length > _MAX_BODY:  # answer without reading the body
                self._write(core.too_large(), close=True)
                return
            body = self.rfile.read(length) if length else b""
            port = self.server.server_address[1]
            response = core.handle(method, self.path,
                                   {name: value for name, value in self.headers.items()},
                                   body, port=port)
            self._write(response)

        def _write(self, response: Response, *, close: bool = False) -> None:
            self.send_response(response.status)
            for name, value in response.headers.items():
                self.send_header(name, value)
            stream = getattr(response, "stream", None)
            if stream is not None:
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                try:
                    for chunk in stream:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self.send_header("Content-Length", str(len(response.body)))
                if close:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(response.body)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

        def log_message(self, *args: object) -> None:  # no request log on stderr
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
