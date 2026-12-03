"""Sticky scroll: which scope headers stay pinned above the first visible line (no wx).

The editor keeps the header lines of the scopes that enclose the text at the top of the view
(class / def / if / for ...) pinned there, outermost first. The scopes come from Scintilla's
fold levels; this module only decides, from four small callbacks, which lines are pinned:

* ``fold_parent(line)``: the header line of the fold block ``line`` is in, -1 for none;
* ``last_child(line)``: the last line of the fold block headed by ``line``;
* ``is_blank(line)``: the line has no text (such a header is skipped, its parent is not);
* ``line_under(n)``: the document line shown ``n`` rows below the top of the view (the view
  knows wrapped and folded lines).

The pinned lines cover the first rows of the view, so the lines that count are those *under*
the panel: the pinned set is the smallest one that is consistent with the number of rows it
covers (:func:`pinned_headers`). When the end of a scope reaches the panel the set shrinks by
that scope's header exactly when its last line has scrolled under the panel (the "push-out"
rule: the innermost header stays while the last line of its block is still visible below the
panel, then it goes).
"""

from __future__ import annotations

from collections.abc import Callable

DEFAULT_ENABLED = True  # ``editor.sticky_scroll``: the one place the default is kept in code
DEFAULT_MAX_LINES = 5
MIN_MAX_LINES = 1
MAX_MAX_LINES = 10


def clamp_max_lines(value: object) -> int:
    """``editor.sticky_scroll_max_lines`` as a usable number (1-10; anything else: 5)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_MAX_LINES
    return max(MIN_MAX_LINES, min(MAX_MAX_LINES, int(value)))


# a statement is searched for at most this many lines above its closing line
MAX_STATEMENT_LINES = 200


def statement_start(
    line: int,
    *,
    indent: Callable[[int], int],
    is_blank: Callable[[int], bool],
    is_closer: Callable[[int], bool],
) -> int:
    """The line where the statement that ``line`` closes begins; ``line`` itself otherwise.

    A header split over lines, as ``def f(`` / arguments / ``) -> None:``, makes the fold
    block of the body start at the *closing* line (``is_closer``: its text begins with ``)``
    or ``]``). The line to show is the one that opens the statement: the nearest line above
    with the same indentation (``indent``) that is not a closing line itself, with only
    deeper or blank lines in between."""
    if not is_closer(line):
        return line
    want = indent(line)
    for n in range(line - 1, max(-1, line - 1 - MAX_STATEMENT_LINES), -1):
        if is_blank(n):
            continue
        have = indent(n)
        if have > want:
            continue
        if have < want:
            break
        if not is_closer(n):
            return n
    return line


def enclosing_headers(
    line: int,
    *,
    fold_parent: Callable[[int], int],
    last_child: Callable[[int], int],
    is_blank: Callable[[int], bool],
    limit: int,
    opener: Callable[[int], int] | None = None,
) -> list[int]:
    """Header lines of the scopes that contain ``line`` (above it), outermost first, at most
    ``limit`` of them (the innermost ones). A header counts only when its fold block really
    reaches ``line`` (``last_child``); blank headers are skipped. ``opener`` maps a header to
    the line shown for it (:func:`statement_start`)."""
    found: list[int] = []
    if opener is not None and limit > 0:
        # ``line`` closes a split header itself: the statement's first line is above it
        start = opener(line)
        if start != line:
            found.append(start)
    seen = line
    parent = fold_parent(line)
    while parent >= 0 and parent < seen and len(found) < limit:
        if last_child(parent) >= line and not is_blank(parent):
            shown = opener(parent) if opener is not None else parent
            if shown not in found:
                found.append(shown)
        seen = parent
        parent = fold_parent(parent)
    found.reverse()
    return found


def pinned_headers(
    *,
    line_under: Callable[[int], int],
    fold_parent: Callable[[int], int],
    last_child: Callable[[int], int],
    is_blank: Callable[[int], bool],
    max_lines: int,
    opener: Callable[[int], int] | None = None,
) -> list[int]:
    """The header lines to pin (outermost first, at most ``max_lines``).

    With ``n`` lines pinned the first ``n`` rows are covered, so the headers wanted are those
    of the line under them, ``line_under(n)``. The result is the first ``n`` for which that
    needs no more than ``n`` headers. When it needs fewer (the scope ended exactly there) the
    previous round's outermost ``n`` stay: the scope's header goes when its last line has
    scrolled under the panel, not a row earlier (no jitter between two sizes)."""
    limit = max(1, max_lines)

    def headers(n: int) -> list[int]:
        return enclosing_headers(
            line_under(n),
            fold_parent=fold_parent,
            last_child=last_child,
            is_blank=is_blank,
            limit=limit,
            opener=opener,
        )

    previous: list[int] = []
    for n in range(limit + 1):
        found = headers(n)
        if len(found) == n:
            return found
        if len(found) < n:
            return previous[:n]
        previous = found
    return previous[:limit]  # not reached: ``headers`` never returns more than ``limit``


def clip_utf8(data: bytes, limit: int) -> bytes:
    """``data`` cut to at most ``limit`` bytes, backed off to a UTF-8 character boundary.

    ``data`` should hold at least one byte past ``limit`` when the line is longer (the byte
    after the cut tells whether the cut falls inside a character)."""
    if len(data) <= limit:
        return data
    cut = max(0, limit)
    while cut > 0 and data[cut] & 0xC0 == 0x80:  # a continuation byte: still inside a character
        cut -= 1
    return data[:cut]
