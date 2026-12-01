"""Fuzzy matching: query characters must appear in order (subsequence).

Scoring rewards matches at word boundaries (start, after ``_-./\\: `` or a lower→Upper
transition), consecutive runs and (for paths) matches in the file name; it penalises gaps.
Several alignments are tried per candidate (tightest window, boundary-greedy and, for paths,
basename-anchored: as much of the query as possible inside the file name) and the best one
wins. Everything is O(len(candidate)) per alignment, no DP — fast enough for the palette and
for scoring survivors of Goto Anything's prefilter (spike S5b).

Hot loops (Goto Anything) use :func:`prepare` once per candidate and :func:`match_prepared`
per query, which skips the per-call boundary analysis.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

SEPARATORS = frozenset("_-./\\: ")
SCORE_MATCH = 16
BONUS_BOUNDARY = 24
BONUS_FIRST_CHAR = 16
BONUS_CONSECUTIVE = 12
BONUS_BASENAME = 10
BONUS_EXACT_CASE = 1
BONUS_EXACT_STEM = 40  # path mode: the query ends with the whole file name stem (goto -> goto.py)
PENALTY_GAP_START = 3
PENALTY_GAP_EXT = 1


@dataclass(frozen=True, slots=True)
class Match:
    score: int
    positions: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Prepared:
    """Per-candidate data reused across queries."""

    text: str
    low: str
    bounds: bytes  # 1 at word-boundary positions
    base_start: int  # start of the file name (path mode); len(text) + 1 otherwise
    stem_end: int = -1  # path mode: end of the file name stem (first '.' after its 1st char)


def fold_case(s: str) -> str:
    """Lowercase ``s`` without changing its length.

    ``str.lower()`` may grow a string (``"İ".lower()`` is ``"i̇"``, two code points), which
    breaks every index shared between a candidate and its lowercase form. Characters whose
    lowercase form is longer keep only its first code point.
    """
    low = s.lower()
    if len(low) == len(s):
        return low
    return "".join(c.lower()[:1] or c for c in s)


def _boundaries(s: str) -> bytes:
    out = bytearray(len(s))
    prev = ""
    for i, c in enumerate(s):
        if (
            i == 0
            or prev in SEPARATORS
            or (prev.islower() and c.isupper())
            or (not prev.isalnum() and c.isalnum())
        ):
            out[i] = 1
        prev = c
    return bytes(out)


def prepare(candidate: str, *, path: bool = False) -> Prepared:
    if path:
        base_start = max(candidate.rfind("/"), candidate.rfind("\\")) + 1
    else:
        base_start = len(candidate) + 1  # no basename bonus
    stem_end = -1
    if path:
        dot = candidate.find(".", base_start + 1)
        stem_end = dot if dot >= 0 else len(candidate)
    return Prepared(candidate, fold_case(candidate), _boundaries(candidate), base_start, stem_end)


def _tight(q: str, low: str) -> list[int] | None:
    # forward: earliest end of a full match
    end = -1
    i = 0
    for c in q:
        i = low.find(c, i)
        if i < 0:
            return None
        end = i
        i += 1
    # backward from end: latest start
    start = end
    j = end + 1
    for c in reversed(q):
        j = low.rfind(c, 0, j)
        start = j
    # forward again inside [start, end]
    pos: list[int] = []
    i = start
    for c in q:
        i = low.find(c, i, end + 1)
        pos.append(i)
        i += 1
    return pos


def _boundary_greedy(
    q: str, low: str, bounds: bytes, start: int = 0, end: int | None = None
) -> list[int] | None:
    pos: list[int] = []
    i = start
    n = len(low) if end is None else end
    for qi, qc in enumerate(q):
        # Prefer continuing a run, else the next boundary occurrence that still leaves room
        # for the rest of the query, else the next occurrence.
        if pos and i < n and low[i] == qc:
            pos.append(i)
            i += 1
            continue
        nxt = low.find(qc, i, n)
        if nxt < 0:
            return None
        j = nxt
        while j >= 0 and not bounds[j]:
            j = low.find(qc, j + 1, n)
        if j >= 0 and _is_subseq(q[qi + 1 :], low, j + 1, n):
            nxt = j
        pos.append(nxt)
        i = nxt + 1
    return pos


def _is_subseq(q: str, low: str, start: int, end: int | None = None) -> bool:
    i = start
    n = len(low) if end is None else end
    for c in q:
        i = low.find(c, i, n)
        if i < 0:
            return False
        i += 1
    return True


def _basename_anchored(q: str, low: str, bounds: bytes, base_start: int) -> list[int] | None:
    """Longest query suffix inside the file name, the rest in the directory part."""
    if base_start <= 0 or base_start >= len(low):
        return None
    # minimal k such that q[k:] is a subsequence of the basename (scan from the right)
    k = len(q)
    j = len(low)
    while k > 0:
        p = low.rfind(q[k - 1], base_start, j)
        if p < 0:
            break
        k -= 1
        j = p
    if k == len(q):
        return None
    tail = _boundary_greedy(q[k:], low, bounds, base_start)
    if tail is None:  # pragma: no cover - guaranteed by the scan above
        return None
    if k == 0:
        return tail
    head = _boundary_greedy(q[:k], low, bounds, 0, base_start)
    return None if head is None else head + tail


def _score(pos: Sequence[int], cand: str, query: str, bounds: bytes, base_start: int) -> int:
    score = 0
    prev = -2
    run_bonus = 0  # boundary bonus of the current consecutive run's first char (fzf-style)
    for qi, p in enumerate(pos):
        s = SCORE_MATCH
        b = BONUS_BOUNDARY if bounds[p] else 0
        if p == 0:
            s += BONUS_FIRST_CHAR
        if p == prev + 1:
            # consecutive chars inherit the run start's boundary bonus, so a word typed in
            # full ranks at least as well as an acronym of scattered word starts
            s += max(b, run_bonus, BONUS_CONSECUTIVE)
        else:
            run_bonus = b
            s += b
            if prev >= 0:
                gap = p - prev - 1
                s -= PENALTY_GAP_START + PENALTY_GAP_EXT * min(gap, 20)
        if p >= base_start:
            s += BONUS_BASENAME
        if cand[p] == query[qi]:
            s += BONUS_EXACT_CASE
        score += s
        prev = p
    # leading unmatched characters cost a little; overall length a tiny bit
    score -= min(pos[0], 10) if pos else 0
    score -= len(cand) // 16
    return score


def match_prepared(query: str, prep: Prepared, q_low: str | None = None) -> Match | None:
    """Match a query (spaces already handled by the caller) against a prepared candidate."""
    q = fold_case(query) if q_low is None else q_low
    if not q:
        return Match(0, ())
    low = prep.low
    best: Match | None = None
    alignments = [_tight(q, low)]
    if alignments[0] is None:
        return None
    alignments.append(_boundary_greedy(q, low, prep.bounds))
    if prep.base_start <= len(low):
        alignments.append(_basename_anchored(q, low, prep.bounds, prep.base_start))
    seen: set[tuple[int, ...]] = set()
    for pos in alignments:
        if pos is None:
            continue
        t = tuple(pos)
        if t in seen:
            continue
        seen.add(t)
        score = _score(pos, prep.text, query, prep.bounds, prep.base_start)
        k = prep.stem_end - prep.base_start
        if 0 < k <= len(t) and t[-1] == prep.stem_end - 1 and t[-k] == prep.base_start:
            score += BONUS_EXACT_STEM
        m = Match(score, t)
        if best is None or m.score > best.score:
            best = m
    return best


def fuzzy_match(query: str, candidate: str, *, path: bool = False) -> Match | None:
    """Match ``query`` against ``candidate``; None if not a subsequence (case-insensitive)."""
    if not path:
        query = query.replace(" ", "")
    if not query:
        return Match(0, ())
    return match_prepared(query, prepare(candidate, path=path))


def fuzzy_filter[T](
    query: str,
    items: Iterable[T],
    *,
    key: Callable[[T], str] = str,
    path: bool = False,
    limit: int | None = None,
) -> list[tuple[T, Match]]:
    """Return matching items sorted by score (desc), then shorter text, then input order."""
    scored: list[tuple[int, int, int, T, Match]] = []
    for idx, it in enumerate(items):
        text = key(it)
        m = fuzzy_match(query, text, path=path)
        if m is not None:
            scored.append((-m.score, len(text), idx, it, m))
    scored.sort(key=lambda t: (t[0], t[1], t[2]))
    if limit is not None:
        scored = scored[:limit]
    return [(t[3], t[4]) for t in scored]
