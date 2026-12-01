"""Word / character changes inside a pair of changed lines (the diff view's "word diff").

:func:`changes` takes a removed line and the added line it is paired with (split pairing of
:mod:`untitled3000.core.diffdoc`) and returns the spans that differ on each side:

* both lines are cut into **tokens**: identifier runs (``foo_bar2``), number runs
  (``1234``), whitespace runs and single other characters (punctuation, symbols, emoji);
* the token lists are diffed with :class:`difflib.SequenceMatcher` (``autojunk=False``);
* changed regions separated by **at most one equal whitespace token** are merged
  (``foo(a, b)`` → ``bar(c, d)`` is one span, not four slivers);
* when the equal part is **under 40 %** of the longer line, there are no spans: the whole
  line is the change and highlighting nearly all of it is noise;
* lines over :data:`MAX_CHARS` characters get no spans (cost and noise).

Offsets are **UTF-16 code units** — the page indexes JavaScript strings — so a character
outside the Basic Multilingual Plane (an emoji) counts 2. ``Span = (start, length)``.
"""

from __future__ import annotations

import difflib
import re

type Span = tuple[int, int]  # (start, length) in UTF-16 code units

#: Lines longer than this (in characters) get no word spans.
MAX_CHARS = 1000
#: Minimum share of the longer line that must be equal for spans to be shown.
MIN_EQUAL = 0.4

_TOKEN = re.compile(r"[^\W\d]\w*|\d+|\s+|.", re.DOTALL)


def tokens(line: str) -> list[str]:
    """The tokens of ``line`` (see the module docstring); they concatenate to ``line``."""
    return _TOKEN.findall(line)


def _u16(s: str) -> int:
    return len(s) if s.isascii() else len(s.encode("utf-16-le", "surrogatepass")) // 2


def _offsets(toks: list[str]) -> list[int]:
    """UTF-16 offset of every token start, plus the end offset."""
    out = [0]
    pos = 0
    for t in toks:
        pos += _u16(t)
        out.append(pos)
    return out


def changes(a: str, b: str) -> tuple[list[Span], list[Span]]:
    """Changed spans of ``a`` (the removed line) and ``b`` (the added line)."""
    if a == b or len(a) > MAX_CHARS or len(b) > MAX_CHARS:
        return [], []
    ta, tb = tokens(a), tokens(b)
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    ops = sm.get_opcodes()
    equal = sum(len(t) for tag, i1, i2, _j1, _j2 in ops if tag == "equal" for t in ta[i1:i2])
    if equal < MIN_EQUAL * max(len(a), len(b)):
        return [], []
    # changed regions in token indices, merged across one equal whitespace token
    regions: list[list[int]] = []  # [i1, i2, j1, j2]
    gap_ok = False  # the equal run since the last region is a single whitespace token
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            gap_ok = i2 - i1 == 1 and ta[i1].isspace()
            continue
        if regions and gap_ok:
            regions[-1][1] = i2
            regions[-1][3] = j2
        else:
            regions.append([i1, i2, j1, j2])
        gap_ok = False
    oa, ob = _offsets(ta), _offsets(tb)
    spans_a: list[Span] = []
    spans_b: list[Span] = []
    for i1, i2, j1, j2 in regions:
        if i2 > i1:
            spans_a.append((oa[i1], oa[i2] - oa[i1]))
        if j2 > j1:
            spans_b.append((ob[j1], ob[j2] - ob[j1]))
    return spans_a, spans_b
