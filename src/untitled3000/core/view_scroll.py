"""Scrolling a view by lines (Plugin API 1.1.0: ``View.scroll_to_line`` and friends) — pure.

Two kinds of lines: **document** lines (what the API speaks, 0-based) and **display rows**
(what the screen shows: a wrapped line takes several rows, a line inside a closed fold
none). The editor converts between them; what is left here is the arithmetic:

* :func:`first_row_for` — the display row to scroll to the top so that a line shows at the
  top, the center or the bottom of a page (Vim's ``zt`` / ``zz`` / ``zb``);
* :func:`clamp_line` — a line number kept inside the text.
"""

from __future__ import annotations

from typing import Literal

type ScrollAt = Literal["top", "center", "bottom"]
SCROLL_AT: tuple[str, ...] = ("top", "center", "bottom")


def first_row_for(row: int, rows: int, page: int, at: str) -> int:
    """The first display row to show so that a line whose first display row is ``row``
    and which takes ``rows`` rows (≥ 1) appears ``at`` the top / center / bottom of a page
    of ``page`` rows (≥ 1). ``center``: the line's first row at the middle row
    (``page // 2`` rows above it); ``bottom``: the line's last row on the page's last row.
    Never below 0. Raises ``ValueError`` for another ``at``."""
    page = max(page, 1)
    rows = max(rows, 1)
    if at == "top":
        first = row
    elif at == "center":
        first = row - page // 2
    elif at == "bottom":
        first = row + rows - page
    else:
        raise ValueError(f'at must be "top", "center" or "bottom", not {at!r}')
    return max(first, 0)


def clamp_line(line: int, count: int) -> int:
    """``line`` kept within a text of ``count`` lines (a text has at least one)."""
    return max(0, min(line, max(count, 1) - 1))
