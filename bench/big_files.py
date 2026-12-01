"""Benchmark: work proportional to a whole big file that runs on every reload / pause.

* Reload line map (review W-3): mapping carets and the scroll position from the old text
  to the reloaded one, for 1 MB and 5 MB Python-like files with many repeated lines and
  scattered changes (runs in a worker thread with the read).
* Outline (W-4): ``python_outline`` of 0.2 / 1 / 5 MB (worker thread, but ``ast.parse``
  holds the GIL: printed for information, the Outline pane waits longer for big files).
* LSP position conversion (W-21): 1000 diagnostics on one 500 000-character line with a
  non-ASCII character, for a server counting in UTF-16.

No windows. Run: uv run python bench/big_files.py
"""

from __future__ import annotations

import random
import sys
import time
from collections.abc import Callable

from _results import record

BUDGET_LINE_MAP_1MB_S = 0.1
BUDGET_LINE_MAP_5MB_S = 0.5
BUDGET_LSP_LINE_S = 0.1

CHUNK = '''class Widget{n}(Base):
    """Docstring {n}."""

    def __init__(self, value: int = {n}) -> None:
        self.value = value

    def method_{n}(self, x):
        return [i * x for i in range(10)]

'''


def best(fn: Callable[[], object], runs: int = 3) -> float:
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return min(out)


def reload_texts(n_lines: int, changes: int) -> tuple[str, str]:
    rnd = random.Random(1)
    pool = ["", "    return result", "        pass", "    }", "", "        self.x = x", "# ---"]
    old = [
        pool[i % len(pool)] if i % 3 == 0 else f"    value_{i % 5000} = compute(item_{i % 97})"
        for i in range(n_lines)
    ]
    new = list(old)
    for _ in range(changes):
        k = rnd.randrange(len(new))
        r = rnd.random()
        if r < 0.4:
            new[k] += " # edited"
        elif r < 0.7:
            new.insert(k, f"    inserted_{k} = {rnd.random()}")
        else:
            del new[k]
    return "\n".join(old), "\n".join(new)


def main() -> int:
    from untitled3000.core.reload import line_map_for
    from untitled3000.core.symbols import python_outline
    from untitled3000.services.lsp import convert

    over = False
    for n_lines, changes, budget in (
        (36_000, 600, BUDGET_LINE_MAP_1MB_S),
        (180_000, 3000, BUDGET_LINE_MAP_5MB_S),
    ):
        old, new = reload_texts(n_lines, changes)
        took = best(lambda old=old, new=new: line_map_for(old, new))
        ok = took <= budget
        over |= not ok
        record(f"reload_line_map_{len(old) / 1e6:.0f}mb_ms", took * 1000, budget=budget * 1000)
        print(
            f"reload line map, {len(old) / 1e6:.1f} MB, {changes} changes: "
            f"{took * 1000:.0f} ms (budget {budget * 1000:.0f} ms){'' if ok else '  OVER'}"
        )
    for mb in (0.2, 1.0, 5.0):
        n = int(mb * 1_000_000 / len(CHUNK.format(n=1000)))
        text = "".join(CHUNK.format(n=i) for i in range(n))
        took = best(lambda text=text: python_outline(text), runs=1)
        print(f"python outline, {mb:.1f} MB: {took * 1000:.0f} ms (worker thread, holds the GIL)")
        record(f"python_outline_{mb:g}mb_ms", took * 1000)
    line = "ż" + "abc, " * 100_000
    ranges = [
        {"start": {"line": 0, "character": k * 499}, "end": {"line": 0, "character": k * 499 + 3}}
        for k in range(1000)
    ]

    def conv() -> None:
        m = convert.PositionMapper("utf-16", to_utf8=True, lines=lambda _u, _n: line)
        for r in ranges:
            convert.range_(m, "file:///x.py", r)  # pyright: ignore[reportArgumentType]

    took = best(conv)
    ok = took <= BUDGET_LSP_LINE_S
    over |= not ok
    record("lsp_1000_ranges_long_line_ms", took * 1000, budget=BUDGET_LSP_LINE_S * 1000)
    print(
        f"LSP: 1000 ranges on a 500k-character line (UTF-16): {took * 1000:.0f} ms "
        f"(budget {BUDGET_LSP_LINE_S * 1000:.0f} ms){'' if ok else '  OVER'}"
    )
    return 2 if over else 0


if __name__ == "__main__":
    sys.exit(main())
