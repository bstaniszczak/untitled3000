"""Spike 5b: fuzzy match strategies on 50k synthetic paths (Ctrl+P budget < 50 ms).

Run: uv run python spikes/s05b_fuzzy_50k.py
"""

from __future__ import annotations

import random
import re
import time

from rapidfuzz import fuzz, process, utils

random.seed(1)
WORDS = ("core ui services lsp dap git github micropython plugins settings commands events "
         "editor minimap sidebar palette quick open status bar views models utils tests bench "
         "widget handler manager client server protocol session project index fuzzy").split()


def make_paths(n: int) -> list[str]:
    out = []
    for i in range(n):
        depth = random.randint(1, 6)
        parts = [random.choice(WORDS) for _ in range(depth)]
        ext = random.choice([".py", ".py", ".md", ".json", ".txt", ".html", ".js"])
        out.append("/".join(parts) + f"/{random.choice(WORDS)}_{i}{ext}")
    return out


def bench(label: str, fn, reps: int = 5) -> None:  # noqa: ANN001
    ts = []
    res = None
    for _ in range(reps):
        t0 = time.perf_counter()
        res = fn()
        ts.append((time.perf_counter() - t0) * 1000)
    print(f"{label:48} min {min(ts):6.1f} ms  ({len(res) if res is not None else '-'} results)")


def main() -> None:
    paths = make_paths(50_000)
    lower = [p.lower() for p in paths]
    q = "edmmpy"  # e.g. editor/minimap*.py

    bench("rapidfuzz extract WRatio (1 thread)",
          lambda: process.extract(q, paths, scorer=fuzz.WRatio,
                                  processor=utils.default_process, limit=50))
    bench("rapidfuzz extract partial_ratio",
          lambda: process.extract(q, lower, scorer=fuzz.partial_ratio, limit=50))

    # Subsequence prefilter: regex e.*d.*m.*m.*p.*y
    pat = re.compile(".*?".join(map(re.escape, q)))
    bench("regex subsequence filter", lambda: [p for p in lower if pat.search(p)])

    # Joined-blob regex: one search over a single big string (fewer Python iterations)
    blob = "\n".join(lower)
    pat2 = re.compile("^[^\n]*?" + "[^\n]*?".join(map(re.escape, q)) + "[^\n]*$", re.M)
    bench("regex subsequence over joined blob", lambda: pat2.findall(blob))

    # Incremental narrowing: next keystroke only filters previous survivors
    cands = [p for p in lower if pat.search(p)]
    q2 = q + "x"
    pat3 = re.compile(".*?".join(map(re.escape, q2)))
    bench("incremental filter (next keystroke)", lambda: [p for p in cands if pat3.search(p)])

    # Filter + score survivors
    def filt_score() -> list:
        c = pat2.findall(blob)
        return process.extract(q, c, scorer=fuzz.WRatio, limit=50)

    bench("blob filter + WRatio on survivors", filt_score)


if __name__ == "__main__":
    main()
