"""Benchmark: small hot paths from the performance review that need no window.

Each case prints its time against a budget; exit code 2 when any is over budget.

* Undo journal (W-29): 20 000 inserts of 200 B joined into one undo step.
* Diagnostics (W-10): a server publishing 2000 files x 20 diagnostics, the status field's
  workspace counts asked after every file.
* File index (W-11): a burst of 300 deleted folders removed from a 100 000-file index
  (``replace`` of the 100 000 paths included).

Run: uv run python bench/hot_paths.py
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable

from _results import record

CASES: list[tuple[str, float, Callable[[], Callable[[], object]]]] = []


def case(name: str, budget_s: float):
    """Register ``setup`` (returns the timed callable) under ``name`` with a budget."""

    def deco(setup: Callable[[], Callable[[], object]]) -> Callable[[], Callable[[], object]]:
        CASES.append((name, budget_s, setup))
        return setup

    return deco


def best(fn: Callable[[], object], runs: int = 3) -> float:
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return min(out)


@case("undo journal: 20 000 inserts of 200 B in one step", 0.1)
def undo_journal() -> Callable[[], object]:
    from untitled3000.core.undo_journal import Op, UndoJournal

    chunk = "x" * 200

    def run() -> None:
        j = UndoJournal(limit_bytes=10**9)
        j.record(Op.insert(0, chunk), start=True)
        for i in range(1, 20_000):
            j.record(Op.insert(i * 200, chunk), start=False)
        j.snapshot()

    return run


@case("diagnostics: publish 2000 files x 20, status counts after each", 0.5)
def diagnostics_counts() -> Callable[[], object]:
    from untitled3000.core.diagnostics import DiagnosticStore

    diags = [
        {
            "range": {"start": {"line": i, "character": 0}, "end": {"line": i, "character": 3}},
            "severity": 1 + i % 4,
            "message": "m",
        }
        for i in range(20)
    ]

    def run() -> None:
        store = DiagnosticStore()
        store.subscribe(lambda _uris: None)
        for f in range(2000):
            store.set(f"file:///c:/p/f{f}.py", "pyright", diags)
            store.counts()

    return run


@case("file index: 300 deleted folders out of 100 000 files, one burst", 0.1)
def file_index_remove_folders() -> Callable[[], object]:
    import tempfile

    from untitled3000.core.file_index import FileIndex

    paths = [f"pkg{d % 10}/mod{d}/sub{f % 5}/file{f}.py" for d in range(1000) for f in range(100)]
    folders = [f"pkg{d % 10}/mod{d}" for d in range(0, 900, 3)]
    root = tempfile.mkdtemp(prefix="u3k-bench-")

    def run() -> None:
        idx = FileIndex(root)
        idx.replace(paths)
        idx.remove_prefixes(folders)

    return run


def main() -> int:
    over = False
    only = sys.argv[1:]
    for name, budget, setup in CASES:
        if only and not any(o in name for o in only):
            continue
        took = best(setup())
        ok = took <= budget
        record(
            re.sub(r"\W+", "_", name).strip("_").lower() + "_ms", took * 1000, budget=budget * 1000
        )
        over |= not ok
        print(
            f"{name}: {took * 1000:.1f} ms (budget {budget * 1000:.0f} ms){'' if ok else '  OVER'}"
        )
    return 2 if over else 0


if __name__ == "__main__":
    sys.exit(main())
