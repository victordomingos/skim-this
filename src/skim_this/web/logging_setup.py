"""Optional, detailed server-side logging for diagnosing web GUI runs.

The web GUI is hard to debug when a run "does nothing": the job, its events
and the LLM calls all happen in background threads.  :func:`setup_logging`
turns on a file (and stderr) log that records the job lifecycle, every
non-token event, each stage and each LLM request, plus full tracebacks on
failure.  It is a no-op unless called, so the default behaviour is unchanged.

Enable it with ``skim-this-serve --log`` (one file per session in the data
dir, ``skim-this-<stamp>.log``) or ``skim-this-serve --log-file PATH``.
Old session logs are pruned automatically: :func:`prune_session_logs` keeps
the newest ``KEEP_SESSION_LOGS`` of them (plus the legacy single-file
``skim-this.log``, until newer ones push it out).
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s: %(message)s"
_DATEFMT = "%H:%M:%S"

KEEP_SESSION_LOGS = 10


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


def session_log_file(data_dir: str) -> str:
    """The log path for this session: ``<data dir>/skim-this-<stamp>.log``.

    One file per session: the stamp is the local start time, so sessions
    never share a log and the old ones can be told apart.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return str(Path(data_dir) / f"skim-this-{stamp}.log")


def prune_session_logs(data_dir: str, keep: int = KEEP_SESSION_LOGS) -> int:
    """Delete the oldest session logs beyond the newest *keep*.

    The candidates are the ``skim-this-*.log`` files in *data_dir* plus
    the legacy single-file ``skim-this.log``; the newest *keep* by
    modification time stay.  Returns how many files were deleted.  A
    missing directory is fine (nothing to prune).
    """
    directory = Path(data_dir)
    if not directory.is_dir():
        return 0
    candidates = list(directory.glob("skim-this-*.log"))
    legacy = directory / "skim-this.log"
    if legacy.is_file():
        candidates.append(legacy)
    if len(candidates) <= keep:
        return 0
    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    deleted = 0
    for path in candidates[keep:]:
        try:
            path.unlink()
            deleted += 1
        except OSError:
            pass
    return deleted
