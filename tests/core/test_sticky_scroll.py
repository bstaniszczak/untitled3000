"""core/sticky_scroll.py: which scope headers stay pinned (no wx)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from untitled3000.core import sticky_scroll as ss

SOURCE = """\
import os
class A:
    x = 1
    def f(self):
        a = 1
        if a:
            b = 2
            c = 3
        d = 4
    def g(self):
        pass
y = 2
class B:
    def h(self):
        pass
""".splitlines()
# 0 import, 1 class A, 2 x, 3 def f, 4 a, 5 if, 6 b, 7 c, 8 d, 9 def g, 10 pass, 11 y,
# 12 class B, 13 def h, 14 pass


class Folds:
    """Fold structure of an indented text (a stand-in for Scintilla's fold levels)."""

    def __init__(self, lines: Sequence[str], hidden: set[int] | None = None) -> None:
        self.lines = list(lines)
        self.hidden = hidden or set()  # lines folded away (not shown)

    def indent(self, line: int) -> int:
        text = self.lines[line]
        return len(text) - len(text.lstrip())

    def blank(self, line: int) -> bool:
        return not self.lines[line].strip()

    def fold_parent(self, line: int) -> int:
        for look in range(line - 1, -1, -1):
            if not self.blank(look) and self.indent(look) < self.indent(line):
                return look
        return -1

    def last_child(self, line: int) -> int:
        last = line
        for look in range(line + 1, len(self.lines)):
            if self.blank(look):
                continue
            if self.indent(look) <= self.indent(line):
                break
            last = look
        return last

    def shown(self) -> list[int]:
        return [n for n in range(len(self.lines)) if n not in self.hidden]

    def pinned(self, top: int, max_lines: int = 5) -> list[int]:
        """Headers pinned when document line ``top`` is the first shown row."""
        shown = self.shown()
        first = shown.index(top)

        def line_under(n: int) -> int:
            return shown[min(first + n, len(shown) - 1)]

        return ss.pinned_headers(
            line_under=line_under,
            fold_parent=self.fold_parent,
            last_child=self.last_child,
            is_blank=self.blank,
            max_lines=max_lines,
        )


def test_clamp_max_lines() -> None:
    assert ss.clamp_max_lines(5) == 5
    assert ss.clamp_max_lines(0) == 1
    assert ss.clamp_max_lines(-3) == 1
    assert ss.clamp_max_lines(99) == 10
    assert ss.clamp_max_lines(2.7) == 2
    assert ss.clamp_max_lines("3") == ss.DEFAULT_MAX_LINES
    assert ss.clamp_max_lines(True) == ss.DEFAULT_MAX_LINES
    assert ss.clamp_max_lines(None) == ss.DEFAULT_MAX_LINES


def enclosing(folds: Folds, line: int, limit: int = 5) -> list[int]:
    return ss.enclosing_headers(
        line,
        fold_parent=folds.fold_parent,
        last_child=folds.last_child,
        is_blank=folds.blank,
        limit=limit,
    )


def test_enclosing_headers_nested_outermost_first() -> None:
    folds = Folds(SOURCE)
    assert enclosing(folds, 6) == [1, 3, 5]
    assert enclosing(folds, 4) == [1, 3]
    assert enclosing(folds, 10) == [1, 9]


def test_enclosing_headers_limit_keeps_the_innermost() -> None:
    folds = Folds(SOURCE)
    assert enclosing(folds, 6, limit=2) == [3, 5]
    assert enclosing(folds, 6, limit=1) == [5]


def test_enclosing_headers_top_level_and_header_lines() -> None:
    folds = Folds(SOURCE)
    assert enclosing(folds, 0) == []
    assert enclosing(folds, 1) == []  # a header at the top is not pinned by itself
    assert enclosing(folds, 3) == [1]


def test_header_must_really_contain_the_line() -> None:
    # a parent reported by the fold levels whose block ended before the line is not pinned
    folds = Folds(SOURCE)

    def stale_parent(line: int) -> int:
        return 9 if line == 11 else folds.fold_parent(line)

    found = ss.enclosing_headers(
        11,
        fold_parent=stale_parent,
        last_child=folds.last_child,
        is_blank=folds.blank,
        limit=5,
    )
    assert found == []  # last_child(9) == 10 < 11


def test_blank_headers_are_skipped_but_not_their_parents() -> None:
    lines = ["class A:", "  ", "    x = 1"]
    folds = Folds(lines)

    def fold_parent(line: int) -> int:
        return {2: 1, 1: 0}.get(line, -1)

    found = ss.enclosing_headers(
        2, fold_parent=fold_parent, last_child=lambda h: 2, is_blank=folds.blank, limit=5
    )
    assert found == [0]


def test_empty_document() -> None:
    folds = Folds([""])
    assert folds.pinned(0) == []
    assert (
        ss.pinned_headers(
            line_under=lambda n: 0,
            fold_parent=lambda line: -1,
            last_child=lambda line: 0,
            is_blank=lambda line: True,
            max_lines=5,
        )
        == []
    )


def test_nothing_pinned_at_the_top_of_the_file() -> None:
    folds = Folds(SOURCE)
    for top in (0, 1):
        assert folds.pinned(top) == []


def test_pinned_set_covers_the_rows_it_hides() -> None:
    folds = Folds(SOURCE)
    # top = x = 1, directly in class A: class A is pinned over that row
    assert folds.pinned(2) == [1]
    # top = def f: class A and def f are pinned, over `def f` and `a = 1`; `if a` is the
    # first row under the panel
    assert folds.pinned(3) == [1, 3]
    # top = a = 1 / if a: the panel covers two rows and `if a` has to be pinned too: three
    assert folds.pinned(4) == [1, 3, 5]
    assert folds.pinned(5) == [1, 3, 5]


def test_max_lines_keeps_the_innermost_scopes() -> None:
    folds = Folds(SOURCE)
    assert folds.pinned(4, max_lines=2) == [3, 5]
    assert folds.pinned(4, max_lines=1) == [3]
    assert folds.pinned(2, max_lines=1) == [1]


def test_push_out_when_the_end_of_a_scope_reaches_the_panel() -> None:
    folds = Folds(SOURCE)
    # the `if a` block (lines 5-7) ends: its header goes as soon as the last rows of the
    # block are under the panel, not before
    assert folds.pinned(5) == [1, 3, 5]
    assert folds.pinned(6) == [1, 3]  # `b = 2`, `c = 3` hidden, `d = 4` first under the panel
    assert folds.pinned(7) == [1, 3]
    assert folds.pinned(8) == [1]  # `d = 4` was the last line of `def f`
    # the last scope header stays while its last line is covered, then everything ends
    assert folds.pinned(9) == [1, 9]
    assert folds.pinned(10) == [1]
    assert folds.pinned(11) == []
    assert folds.pinned(13) == [12, 13]


def test_pinned_set_never_flaps_between_two_sizes() -> None:
    # two scopes ending on the same line: every top gives one stable, bounded answer
    lines = ["def a():", "    if x:", "        if y:", "            z = 1", "q = 1", "r = 2"]
    folds = Folds(lines)
    results = [folds.pinned(top) for top in range(len(lines))]
    assert results == [[], [0, 1, 2], [0, 1], [0], [], []]
    assert all(len(r) <= 5 for r in results)


def test_folded_lines_are_not_rows() -> None:
    # `def f` is folded: lines 4..8 are hidden, the row after `def f` is `def g`
    folds = Folds(SOURCE, hidden={4, 5, 6, 7, 8})
    assert folds.pinned(3) == [1]  # top = def f (folded header): its parent is pinned
    assert folds.pinned(9) == [1, 9]
    assert folds.pinned(10) == [1]


def test_wrapped_line_counts_as_one_document_line() -> None:
    # line_under repeats the same document line for the rows of a wrapped line
    folds = Folds(SOURCE)
    rows = [4, 4, 4, 5, 6]  # line 4 wraps over three rows

    def line_under(n: int) -> int:
        return rows[min(n, len(rows) - 1)]

    found = ss.pinned_headers(
        line_under=line_under,
        fold_parent=folds.fold_parent,
        last_child=folds.last_child,
        is_blank=folds.blank,
        max_lines=5,
    )
    assert found == [1, 3]


def test_headers_callbacks_are_cheap() -> None:
    folds = Folds(SOURCE)
    calls = 0

    def counted(fn: Callable[[int], int]) -> Callable[[int], int]:
        def wrapper(line: int) -> int:
            nonlocal calls
            calls += 1
            return fn(line)

        return wrapper

    ss.pinned_headers(
        line_under=lambda n: 6 + n,
        fold_parent=counted(folds.fold_parent),
        last_child=counted(folds.last_child),
        is_blank=folds.blank,
        max_lines=5,
    )
    assert calls < 60


def test_clip_utf8_never_cuts_a_character() -> None:
    from untitled3000.core.sticky_scroll import clip_utf8

    text = ("a" * 998 + "żółw").encode("utf-8")  # "ż" starts at byte 998, 2 bytes
    assert clip_utf8(text, 1000) == ("a" * 998).encode() + "ż".encode()
    assert clip_utf8(text, 999) == ("a" * 998).encode()  # would split "ż"
    assert clip_utf8(b"abc", 1000) == b"abc"
    assert clip_utf8(b"abcd", 3) == b"abc"
    emoji = ("x" + "\U0001f600" * 3).encode("utf-8")  # 4-byte characters
    for limit in range(len(emoji)):
        clipped = clip_utf8(emoji, limit)
        clipped.decode("utf-8")  # always valid
        assert len(clipped) <= limit
    assert clip_utf8(b"\x80\x80\x80", 1) == b""


SPLIT = """\
class A:
    def f(
        self,
        a,
    ) -> None:
        x = 1
        if (
            x
            and a
        ):
            y = [
                1,
            ]
            z = 2
        w = 3
    def g(self):
        pass
""".splitlines()
# 0 class A, 1 def f(, 2 self, 3 a, 4 ) -> None:, 5 x, 6 if (, 7 x, 8 and a, 9 ):, 10 y = [,
# 11 1, 12 ], 13 z, 14 w, 15 def g, 16 pass


def _split_enclosing(line: int) -> list[int]:
    folds = Folds(SPLIT)

    def closer(n: int) -> bool:
        return SPLIT[n].lstrip()[:1] in (")", "]")

    def opener(n: int) -> int:
        return ss.statement_start(n, indent=folds.indent, is_blank=folds.blank, is_closer=closer)

    return ss.enclosing_headers(
        line,
        fold_parent=folds.fold_parent,
        last_child=folds.last_child,
        is_blank=folds.blank,
        limit=5,
        opener=opener,
    )


def test_a_header_split_over_lines_shows_its_first_line() -> None:
    # the body's fold block starts at ") -> None:"; the line to pin is "def f("
    assert _split_enclosing(5) == [0, 1]
    assert _split_enclosing(13) == [0, 1, 6]  # class, def f(, if (
    assert _split_enclosing(14) == [0, 1]
    assert _split_enclosing(2) == [0, 1]  # inside the argument list: no duplicate
    assert _split_enclosing(16) == [0, 15]
    # the closing line itself is still inside its statement (no gap while scrolling past)
    assert _split_enclosing(4) == [0, 1]
    assert _split_enclosing(9) == [0, 1, 6]


def test_statement_start_leaves_other_lines_alone() -> None:
    folds = Folds(SPLIT)

    def closer(n: int) -> bool:
        return SPLIT[n].lstrip()[:1] in (")", "]")

    def start(n: int) -> int:
        return ss.statement_start(n, indent=folds.indent, is_blank=folds.blank, is_closer=closer)

    assert start(1) == 1 and start(6) == 6 and start(15) == 15
    assert start(4) == 1 and start(9) == 6 and start(12) == 10
    # a closing line with nothing to open it at its indentation stays
    lone = ["x = (", "    1", "  )", "    y"]
    lone_folds = Folds(lone)
    assert (
        ss.statement_start(
            2,
            indent=lone_folds.indent,
            is_blank=lone_folds.blank,
            is_closer=lambda n: lone[n].lstrip()[:1] == ")",
        )
        == 2
    )
