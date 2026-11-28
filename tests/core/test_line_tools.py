"""Pure parts of the built-in Line Tools plugin."""

from __future__ import annotations

from untitled3000.plugins.line_tools.lines import (
    line_blocks,
    reverse_lines,
    sort_lines,
    split_eol,
    unique_lines,
)


def test_sort() -> None:
    lines = ["pear", "Apple", "apple", "banana"]
    assert sort_lines(lines) == ["Apple", "apple", "banana", "pear"]
    assert sort_lines(lines, reverse=True) == ["pear", "banana", "apple", "Apple"]
    # case-insensitive and stable: "Apple" stays before "apple"
    assert sort_lines(["b", "Apple", "apple", "A"], case_sensitive=False) == [
        "A",
        "Apple",
        "apple",
        "b",
    ]


def test_reverse_and_unique() -> None:
    assert reverse_lines(["a", "b", "c"]) == ["c", "b", "a"]
    assert unique_lines(["a", "b", "a", "A", "b"]) == ["a", "b", "A"]
    assert unique_lines(["a", "b", "a", "A", "b"], case_sensitive=False) == ["a", "b"]


def test_blocks() -> None:
    # one empty selection: the whole file
    assert line_blocks([(3, 3, 2, True)], 10) == [(0, 9)]
    # a selection ending at column 0 of the next line leaves that line out
    assert line_blocks([(1, 3, 0, False)], 10) == [(1, 2)]
    # several carets: one block per line, overlapping ones merged, sorted
    assert line_blocks([(5, 6, 1, False), (1, 1, 0, True), (6, 7, 3, False)], 10) == [
        (1, 1),
        (5, 7),
    ]
    assert line_blocks([(0, 0, 0, True)], 0) == [(0, 0)]


def test_split_eol() -> None:
    assert split_eol("a\r\nb") == (["a", "b"], "\r\n")
    assert split_eol("a\nb") == (["a", "b"], "\n")
