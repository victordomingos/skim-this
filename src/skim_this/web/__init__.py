"""32c — the web GUI: a local web interface for skim this.

The HTTP behaviour lives in :mod:`~skim_this.web.core`; this module is the
command.  ``skim-this-serve`` (or ``python -m skim_this.web``) starts
:func:`serve` on this computer and opens the page in the browser.

Two adapters can serve the core: the built-in ``ThreadingHTTPServer``
(standard library, :mod:`~skim_this.web.server_stdlib`) and Starlette +
uvicorn (:mod:`~skim_this.web.server_starlette`, installed with
``pip install "skim-this[web]"`` — the recommended server).
:func:`choose_server` picks Starlette when both packages import and the
built-in server otherwise; ``--server {starlette,stdlib}`` asks for one, and
an unavailable Starlette is an error (exit 2).  The built-in server is used
**because Starlette is missing** (not because it was asked for) and stderr
gets a one-line warning.

Importing this package stays light: no Typer, no CLI, no Starlette, no
uvicorn, and nothing here reads the environment.  The adapters are imported
inside :func:`serve` only when they are chosen, and the starlette/uvicorn
imports happen only when :func:`choose_server` checks or the Starlette
adapter runs.
"""

from __future__ import annotations

import argparse
import sys
from typing import Callable

DEFAULT_PORT = 8765

SERVERS = ("starlette", "stdlib")

_MISSING = 'Starlette and uvicorn are not installed: pip install "skim-this[web]"'

_WARNING = ('Using Python\'s built-in web server. It is fine on this computer; for the recommended server, '
            'install "skim-this[web]".')


class ServerUnavailable(RuntimeError):
    """The requested server is not installed on this computer."""


def _installed() -> bool:
    try:
        import starlette  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        return False
    return True


def choose_server(requested: str | None = None) -> str:
    """Which server ``skim-this-serve`` runs.

    ``"stdlib"`` when asked for; ``"starlette"`` when asked for and both
    ``starlette`` and ``uvicorn`` import, else :class:`ServerUnavailable`;
    with ``None``, ``"starlette"`` when both import, else ``"stdlib"``.
    The imports are tried when this runs (nothing at package import time).
    """
    if requested == "stdlib":
        return "stdlib"
    if not _installed():
        if requested == "starlette":
            raise ServerUnavailable(_MISSING)
        return "stdlib"
    return "starlette"


def serve(core, *, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
          server: str = "stdlib", open_browser: bool = True,
          on_ready: Callable[[str, Callable[[], None]], None] | None = None) -> int:
    """Serve *core* at ``http://<host>:<port>/`` and block until stopped.

    *server* picks the adapter module (``server_stdlib`` or
    ``server_starlette``); the rest is the same for both.  Prints the URL,
    opens the browser when *open_browser*, and calls ``on_ready(url, stop)``
    when given — ``stop()`` ends the serving.  Returns 0 when stopped (or on
    Ctrl+C); a port already in use prints a message on stderr and returns 1.
    """
    import webbrowser

    if server == "starlette":
        from .server_starlette import make_server
    else:
        from .server_stdlib import make_server

    try:
        server_ = make_server(core, host=host, port=port)
    except OSError:
        print(f"skim-this-serve: port {port} is already in use (try --port)",
              file=sys.stderr)
        return 1

    url = f"http://{host}:{server_.server_address[1]}/"
    print(f"skim this: {url} (Ctrl+C to stop)")

    if open_browser:
        webbrowser.open(url)

    if on_ready is not None:
        on_ready(url, server_.shutdown)

    try:
        server_.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server_.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    """``skim-this-serve``: parse the options, choose a server, build a core, serve."""
    parser = argparse.ArgumentParser(
        prog="skim-this-serve",
        description="Start the skim this web interface on this computer.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"port to listen on (default: {DEFAULT_PORT})")
    parser.add_argument("--server", choices=SERVERS, default=None,
                        help="which server to run (default: choose: Starlette when "
                             'installed, "skim-this[web]", else the built-in one)')
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open a browser window")
    parser.add_argument("--log", action="store_true",
                        help="write a detailed log of jobs, events and LLM "
                             "calls to a per-session file in the data dir "
                             "(skim-this-<stamp>.log; the oldest beyond the "
                             "newest ten are pruned)")
    parser.add_argument("--log-file", metavar="PATH", default=None,
                        help="write the detailed log to PATH (implies --log)")
    args = parser.parse_args(argv)

    try:
        server = choose_server(args.server)
    except ServerUnavailable as error:
        print(f"skim-this-serve: {error}", file=sys.stderr)
        return 2

    if server == "stdlib" and args.server != "stdlib":
        print(_WARNING, file=sys.stderr)

    from .core import WebCore
    from skim_this import config
    from skim_this.storage import ensure_migrated

    data_dir = str(config.data_dir())
    # The one database (settings, history, YouTube cache) is ready before
    # the first request; the legacy files are moved into it once.
    ensure_migrated(data_dir, config.cache_dir())
    if args.log or args.log_file:
        from .logging_setup import (prune_session_logs, session_log_file,
                                    setup_logging)
        log_file = args.log_file or session_log_file(data_dir)
        setup_logging(log_file)
        prune_session_logs(data_dir)
        print(f"skim this: logging to {log_file}", file=sys.stderr)

    return serve(WebCore(server=server, data_dir=data_dir,
                         cache_dir=config.cache_dir()),
                 server=server, port=args.port,
                 open_browser=not args.no_browser)
