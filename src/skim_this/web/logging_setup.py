"""Optional, detailed server-side logging for diagnosing web GUI runs.

The web GUI is hard to debug when a run "does nothing": the job, its events
and the LLM calls all happen in background threads.  :func:`setup_logging`
turns on a file (and stderr) log that records the job lifecycle, every
non-token event, each stage and each LLM request, plus full tracebacks on
failure.  It is a no-op unless called, so the default behaviour is unchanged.

Enable it with ``skim-this-serve --log`` (writes to ``<data dir>/skim-this.log``)
or ``skim-this-serve --log-file PATH``.
"""

from __future__ import annotations

import logging
import sys

_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s: %(message)s"
_DATEFMT = "%H:%M:%S"


def setup_logging(log_file: str | None = None, *, to_stderr: bool = True) -> None:
    """Configure the ``skim_this`` logger for detailed web-GUI logging.

    *log_file*: when given, a ``FileHandler`` writes every record (DEBUG and
    up) to this path, created if missing.  *to_stderr*: also echo records to
    stderr (at INFO, so the console stays readable while the file is
    exhaustive).  Safe to call more than once: earlier handlers are removed
    first, so nothing is duplicated.
    """
    root = logging.getLogger("skim_this")
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    if to_stderr:
        stream_handler = logging.StreamHandler(sys.stderr)
        # INFO on the console: the file already carries DEBUG.
        stream_handler.setLevel(logging.INFO)
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)
