"""Benchmark the diff view's document model (``core/diffdoc.py`` + ``core/intraline.py``).

Run: uv run python bench/diffdoc.py [--lines N ...] [--every K] [--repeat R]

For each size (default 5 000 and 50 000 lines) a synthetic Python-like file gets a change
every K lines (default 50: one modified + one inserted line). Prints the median time of
``from_hunks`` (hunks from difflib, laid over the whole file), ``from_texts``,
``to_wire`` (with word spans) and the size of the wire form as compact JSON. The target
for 5 000 lines is well under 150 ms for build + intraline + wire.
"""

from __future__ import annotations

import argparse
import difflib
import json
import statistics
import time
from collections.abc import Callable

from untitled3000.core.diffdoc import from_hunks, from_texts
from untitled3000.core.gitdiff import FileDiff, parse_diff


def make_pair(n: int, every: int) -> tuple[str, str]:
    old = [f"    value_{i} = compute(alpha, beta, {i})  # comment {i % 7}" for i in range(n)]
    new = list(old)
    for i in range(5, n, every):
        new[i] = new[i].replace("beta", "gamma")
        new.insert(i + 1, f"    extra_{i} = {i}")
    return "\n".join(old) + "\n", "\n".join(new) + "\n"


def unified(old: str, new: str) -> FileDiff:
    body = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), "a/f", "b/f", n=3
    )
    (fd,) = parse_diff(("diff --git a/f b/f\n" + "".join(body)).encode())
    return fd


def timed[T](fn: Callable[[], T], repeat: int) -> tuple[float, T]:
    times: list[float] = []
    result: T | None = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    assert result is not None
    return statistics.median(times), result


def bench(n: int, every: int, repeat: int) -> None:
    old, new = make_pair(n, every)
    fd = unified(old, new)
    t_hunks, doc = timed(lambda: from_hunks(old, new, fd, max_lines=10**9), repeat)
    t_texts, doc2 = timed(lambda: from_texts(old, new), repeat)
    t_wire, wire = timed(doc.to_wire, repeat)
    t_plain, _ = timed(lambda: doc.to_wire(word_diff=False), repeat)
    t_json, data = timed(lambda: json.dumps(wire, separators=(",", ":")), repeat)
    assert doc.complete and doc2.complete
    print(
        f"{n:>6} lines, {len(doc.rows)} rows, {len(fd.hunks)} hunks:"
        f" from_hunks {t_hunks:6.1f} ms | from_texts {t_texts:6.1f} ms"
        f" | to_wire {t_wire:6.1f} ms (no words {t_plain:6.1f} ms)"
        f" | json.dumps {t_json:6.1f} ms, {len(data) / 1e6:.2f} MB"
        f" | build + wire {t_hunks + t_wire:6.1f} ms"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lines", type=int, nargs="*", default=[5000, 50000])
    ap.add_argument("--every", type=int, default=50)
    ap.add_argument("--repeat", type=int, default=5)
    args = ap.parse_args()
    for n in args.lines:
        bench(n, args.every, args.repeat)


if __name__ == "__main__":
    main()
