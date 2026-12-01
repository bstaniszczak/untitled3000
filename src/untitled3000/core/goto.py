"""Goto Anything (Ctrl+P): query parsing and a fast fuzzy matcher over the file index.

Query forms (:func:`parse_goto_query`)::

    foo            files matching "foo"
    foo:12         file + line            foo:12:5   file + line + column
    :12            line in the current file   :12:5
    foo@bar        symbol "bar" in the best file (this module only parses it)
    @bar           symbol in the current file
    #bar           workspace symbol (parsed only)

Matching (:class:`GotoMatcher`), pure Python, budget < 50 ms per keystroke on 50k paths:

1. **Prefilter** — subsequence test with C-level string ops (``in`` for one character, a
   compiled ``a.*?b.*?c`` regex otherwise) over the index or, when the new query extends
   the previous one, only over the previous survivors (*incremental narrowing*).
2. **Candidate cut** — when many paths survive (short queries), pick the most promising ones
   cheaply instead of scoring all: file names starting with / containing the query, then
   paths whose file name contains it as a subsequence, then the shortest of the rest.
   MRU files always get scored.
3. **Scoring** — :func:`core.fuzzy.match_prepared` (path mode: basename bonus,
   basename-anchored alignment) on at most ``score_limit`` candidates; MRU boost; top N.

A matcher instance is not thread-safe: use it from one thread (e.g. a single worker) at a
time. Results are plain dataclasses.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from untitled3000.core.fuzzy import Prepared, fold_case, match_prepared, prepare

# -- query parsing ---------------------------------------------------------------------------


class GotoKind(StrEnum):
    FILE = "file"  # file (optionally with line/col or @symbol)
    LINE = "line"  # line in the current file
    SYMBOL = "symbol"  # @symbol in the current file
    WORKSPACE_SYMBOL = "workspace_symbol"  # #symbol


@dataclass(frozen=True, slots=True)
class GotoQuery:
    kind: GotoKind
    file: str = ""  # file part, normalised for matching (no spaces, "/" separators)
    line: int | None = None
    col: int | None = None
    symbol: str | None = None
    raw: str = ""


_LINE_SUFFIX = re.compile(r":(\d*)(?::(\d*))?$")


def _norm_file_query(s: str) -> str:
    return s.replace(" ", "").replace("\\", "/")


def _int(s: str | None) -> int | None:
    # a hostile ":" + thousands of digits would make int() raise ValueError
    return (int(s) if len(s) <= 18 else 10**18) if s else None


def parse_goto_query(text: str) -> GotoQuery:
    raw = text
    s = text.strip()
    if s.startswith("#"):
        return GotoQuery(GotoKind.WORKSPACE_SYMBOL, symbol=s[1:].strip(), raw=raw)
    if s.startswith("@"):
        return GotoQuery(GotoKind.SYMBOL, symbol=s[1:].strip(), raw=raw)
    if s.startswith(":"):
        m = _LINE_SUFFIX.match(s)
        if m:
            return GotoQuery(GotoKind.LINE, line=_int(m.group(1)), col=_int(m.group(2)), raw=raw)
    at = s.find("@")
    if at > 0:
        return GotoQuery(
            GotoKind.FILE, file=_norm_file_query(s[:at]), symbol=s[at + 1 :].strip(), raw=raw
        )
    line = col = None
    m = _LINE_SUFFIX.search(s)
    # "C:" of a pasted absolute Windows path is not a line suffix
    if m and not (m.start() == 1 and s[:1].isalpha() and not m.group(1)):
        line, col = _int(m.group(1)), _int(m.group(2))
        s = s[: m.start()]
    return GotoQuery(GotoKind.FILE, file=_norm_file_query(s), line=line, col=col, raw=raw)


# -- matching --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GotoItem:
    path: str  # root-relative "/" path as given to the matcher
    score: int
    positions: tuple[int, ...]  # indexes into ``path`` for highlighting
    mru: bool = False


MRU_BONUS = 60  # most recent file; decays linearly over the MRU list
SCORE_LIMIT = 1200  # max candidates fully scored per keystroke


class GotoMatcher:
    def __init__(
        self,
        paths: Sequence[str] = (),
        *,
        mru: Iterable[str] = (),
        limit: int = 50,
        score_limit: int = SCORE_LIMIT,
    ) -> None:
        self.limit = limit
        self.score_limit = score_limit
        self._version: object = None
        self._paths: Sequence[str] = ()
        self._lows: list[str] = []
        self._bases: list[str] = []
        self._prepared: dict[int, Prepared] = {}
        self._mru: dict[int, int] = {}  # path index -> MRU rank (0 = most recent)
        self._mru_paths: list[str] = []
        self._last_q = ""
        self._last_survivors: list[int] | None = None
        self.set_paths(paths)
        self.set_mru(mru)

    # -- data ------------------------------------------------------------------------------

    def set_paths(self, paths: Sequence[str], version: object = None) -> None:
        """Replace the candidate list. With a ``version`` (e.g. ``FileIndex.version``) an
        unchanged list is detected cheaply and caches are kept."""
        if version is not None and version == self._version:
            return
        self._version = version
        self._paths = paths
        self._lows = [fold_case(p) for p in paths]
        self._bases = [lw[lw.rfind("/") + 1 :] for lw in self._lows]
        self._prepared = {}
        self._last_q = ""
        self._last_survivors = None
        self._index_mru()

    def set_mru(self, paths: Iterable[str]) -> None:
        """Recently opened files, most recent first (root-relative, like the index). The
        same list as before keeps the index (Goto Anything sets it on every keystroke)."""
        mru = list(dict.fromkeys(paths))
        if mru == self._mru_paths:
            return
        self._mru_paths = mru
        self._index_mru()

    def _index_mru(self) -> None:
        self._mru = {}
        if not self._mru_paths:
            return
        wanted = {p: r for r, p in enumerate(self._mru_paths)}
        for i, p in enumerate(self._paths):
            r = wanted.get(p)
            if r is not None:
                self._mru[i] = r

    def __len__(self) -> int:
        return len(self._paths)

    def _prep(self, i: int) -> Prepared:
        p = self._prepared.get(i)
        if p is None:
            p = self._prepared[i] = prepare(self._paths[i], path=True)
        return p

    # -- matching ------------------------------------------------------------------------

    def match(self, query: str, limit: int | None = None) -> list[GotoItem]:
        """Top matches for a file query (use :func:`parse_goto_query` first for ``foo:12``)."""
        limit = self.limit if limit is None else limit
        q = _norm_file_query(query)
        if not q:
            self._last_q, self._last_survivors = "", None
            return self._mru_items(limit)
        ql = fold_case(q)
        survivors = self._filter(ql)
        self._last_q, self._last_survivors = ql, survivors
        cands = self._cut(ql, survivors)
        mru = self._mru
        n_mru = max(len(self._mru_paths), 1)
        scored: list[tuple[int, int, int, GotoItem]] = []
        for i in cands:
            m = match_prepared(q, self._prep(i), ql)
            if m is None:  # pragma: no cover - survivors are subsequence matches
                continue
            score = m.score
            r = mru.get(i)
            if r is not None:
                score += MRU_BONUS * (n_mru - r) // n_mru
            path = self._paths[i]
            scored.append((-score, len(path), i, GotoItem(path, score, m.positions, r is not None)))
        best = heapq.nsmallest(limit, scored, key=lambda t: (t[0], t[1], t[2]))
        return [t[3] for t in best]

    def _mru_items(self, limit: int) -> list[GotoItem]:
        ranked = sorted(self._mru.items(), key=lambda kv: kv[1])[:limit]
        return [GotoItem(self._paths[i], 0, (), True) for i, _ in ranked]

    def _filter(self, ql: str) -> list[int]:
        prev = self._last_survivors
        lows = self._lows
        if prev is not None and self._last_q and ql.startswith(self._last_q):
            pool: Iterable[int] = prev
        else:
            pool = range(len(lows))
        if len(ql) == 1:
            return [i for i in pool if ql in lows[i]]
        search = _subseq_regex(ql)
        if isinstance(pool, range):
            # first char + last char membership is a cheap C-level pre-pass
            a, z = ql[0], ql[-1]
            return [i for i in pool if a in (s := lows[i]) and z in s and search(s)]
        return [i for i in pool if search(lows[i])]

    def _cut(self, ql: str, survivors: list[int]) -> list[int]:
        limit = self.score_limit
        if len(survivors) <= limit:
            return survivors
        bases = self._bases
        lows = self._lows
        chosen: dict[int, None] = {i: None for i in self._mru if _subseq_in(ql, lows[i])}

        def take(items: Iterable[int]) -> bool:
            items = list(items)
            room = limit - len(chosen)
            if len(items) > room:
                items = heapq.nsmallest(room, items, key=lambda i: len(lows[i]))
            chosen.update(dict.fromkeys(items))
            return len(chosen) >= limit

        if take(i for i in survivors if bases[i].startswith(ql)):
            return list(chosen)
        if take(i for i in survivors if ql in bases[i] and i not in chosen):
            return list(chosen)
        if len(ql) > 1:
            search = _subseq_regex(ql)
            if take(i for i in survivors if i not in chosen and search(bases[i])):
                return list(chosen)
        take(i for i in survivors if i not in chosen)
        return list(chosen)


def _subseq_in(q: str, s: str) -> bool:
    i = 0
    for c in q:
        i = s.find(c, i)
        if i < 0:
            return False
        i += 1
    return True


def _subseq_regex(q: str) -> Callable[[str], re.Match[str] | None]:
    """``match`` of a backtracking-free subsequence regex ``[^a]*+a[^b]*+b…``.

    The naive ``a.*?b.*?c`` backtracks heavily on strings that do *not* match (95 ms vs a few
    ms over 24k paths for a 5-char query); possessive negated classes make it a linear scan.
    """
    return re.compile("".join(f"[^{e}]*+{e}" for e in map(re.escape, q)), re.DOTALL).match
