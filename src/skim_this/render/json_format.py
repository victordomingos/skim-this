"""JSON renderer.

Moved from ``_render_json`` in ``skim_this.cli`` (line 557).
Only imports the standard library and ``skim_this.models``.
"""

from __future__ import annotations

import json

from skim_this.models import Report


def to_json(report: Report) -> str:
    """Build a JSON output string."""
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
