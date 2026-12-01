"""Benchmark the wx-free LSP models on synthetic Python.

Run: uv run python bench/lsp_models.py [--lines N] [--symbols N] [--items N]

* ``python_outline`` on an N-line file (budget ≲ 50 ms for 5000 lines; ``ast.parse`` alone is
  reported for comparison — it dominates).
* ``SymbolMatcher.match`` on N symbols (budget ≤ 10 ms for 5000): cold (new matcher, nothing
  prepared) and per keystroke while typing a query (incremental narrowing, warm cache).
* ``filter_completions`` on N completion items (one keystroke; lists are usually much
  smaller after the server's own filtering).
"""

from __future__ import annotations

import argparse
import ast
import time
from collections.abc import Callable

from _results import record

from untitled3000.core.completion import completion_item_from_lsp, filter_completions
from untitled3000.core.symbols import SymbolMatcher, flatten, python_outline
from untitled3000.core.textpos import Pos

BLOCK = """\
class Klasa{i}(Base):
    \"\"\"Docstring for class {i} — zażółć.\"\"\"
    LIMIT_{i} = {i}

    def method_{i}(self, a: int, b: str = 'x') -> dict[str, int]:
        result = {{k: v for k, v in zip(a, b) if v}}
        for item in range(10):
            if item % 2:
                result[str(item)] = item * 2
        return result

    @property
    def value_{i}(self):
        return self._value_{i}


def function_{i}(x, *args, **kwargs):
    try:
        return call(x, *args, **kwargs)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


"""  # 23 lines, 5 symbols


def synthetic(lines: int) -> str:
    n = lines // 23 + 1
    return "".join(BLOCK.format(i=i) for i in range(n))


def best_ms(fn: Callable[[], object], repeat: int = 7) -> float:
    best = float("inf")
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - t)
    return best * 1000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=int, default=5000)
    ap.add_argument("--symbols", type=int, default=5000)
    ap.add_argument("--items", type=int, default=5000)
    args = ap.parse_args()

    text = synthetic(args.lines)
    print(f"python_outline, {text.count(chr(10))} lines:")
    print(f"  ast.parse        {best_ms(lambda: ast.parse(text)):6.1f} ms")
    outline = best_ms(lambda: python_outline(text))
    print(f"  python_outline   {outline:6.1f} ms  (budget 50)")
    record(f"python_outline_{args.lines}_lines_ms", outline, budget=50.0)

    syms = flatten(python_outline(synthetic(args.symbols * 23 // 5 + 23)))[: args.symbols]
    print(f"SymbolMatcher, {len(syms)} symbols (budget 10 ms):")
    worst_cold = 0.0
    for q in ("m", "met", "method_1", "k.v", "Klasa99", "zzz"):
        cold = best_ms(lambda q=q: SymbolMatcher(syms).match(q))
        worst_cold = max(worst_cold, cold)
        print(f"  cold {q!r:12} {cold:6.2f} ms")
    record("symbol_match_cold_max_ms", worst_cold, budget=10.0)
    for q in ("method_12", "kvalue"):
        m = SymbolMatcher(syms)
        worst = 0.0
        for k in range(1, len(q) + 1):
            t = time.perf_counter()
            m.match(q[:k])
            worst = max(worst, (time.perf_counter() - t) * 1000)
        print(f"  typing {q!r:10} worst keystroke {worst:6.2f} ms")

    items = [
        completion_item_from_lsp({"label": f"some_identifier_{i}_value", "sortText": f"{i:05}"}, i)
        for i in range(args.items)
    ]
    for line in ("x = s", "x = sid", "x = some_identifier_42"):
        ms = best_ms(lambda line=line: filter_completions(items, line, Pos(0, len(line))))
        print(f"filter_completions {len(items)} items {line!r:26} {ms:6.1f} ms")


if __name__ == "__main__":
    main()
