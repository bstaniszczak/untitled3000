"""Machine-readable benchmark results, for ``bench/run_ci.py`` (standard library only).

A benchmark script prints its human-readable lines as before and also calls :func:`record`
for each measured value that has a budget (or is worth tracking). Nothing happens unless
``U3K_BENCH_RESULTS`` names a file: then one JSON object per line is appended to it::

    {"label": "keystroke-1mb", "metric": "keystroke_p95_ms", "value": 7.9,
     "budget": 16.0, "unit": "ms"}

``label`` is ``U3K_BENCH_LABEL`` (the runner sets it per invocation, e.g. ``startup`` and
``startup-session`` for two runs of ``startup.py``), else the script's file name.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def record(metric: str, value: float, *, budget: float | None = None, unit: str = "ms") -> None:
    """Append one measured ``value`` (``budget``: the limit it should stay under or at)."""
    path = os.environ.get("U3K_BENCH_RESULTS")
    if not path:
        return
    label = os.environ.get("U3K_BENCH_LABEL") or Path(sys.argv[0]).stem
    row = {"label": label, "metric": metric, "value": round(value, 3), "budget": budget}
    row["unit"] = unit
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
