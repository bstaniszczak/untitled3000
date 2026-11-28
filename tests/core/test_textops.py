from __future__ import annotations

from untitled3000.core.textops import (
    join_lines,
    map_column,
    toggle_block_comment,
    toggle_line_comments,
    trailing_whitespace_ranges,
)


def test_comment_aligns_at_min_indent_and_skips_blank() -> None:
    lines = ["    if x:", "        y = 1", "", "    z = 2"]
    assert toggle_line_comments(lines, "#") == [
        "    # if x:",
        "    #     y = 1",
        "",
        "    # z = 2",
    ]


def test_uncomment_when_all_commented() -> None:
    lines = ["    # if x:", "    #     y = 1", "", "#z"]
    assert toggle_line_comments(lines, "#") == ["    if x:", "        y = 1", "", "z"]


def test_mixed_block_gets_commented() -> None:
    assert toggle_line_comments(["# a", "b"], "#") == ["# # a", "# b"]


def test_roundtrip() -> None:
    lines = ["def f():", "    return 1", "", "\tx = 2"]
    assert toggle_line_comments(toggle_line_comments(lines, "//"), "//") == lines


def test_only_blank_lines_unchanged() -> None:
    assert toggle_line_comments(["", "  "], "#") == ["", "  "]


def test_block_comment_wrap_unwrap() -> None:
    assert toggle_block_comment("a = 1", "/*", "*/") == "/* a = 1 */"
    assert toggle_block_comment("/* a = 1 */", "/*", "*/") == "a = 1"
    assert toggle_block_comment("  <!--x-->  ", "<!--", "-->") == "  x  "


def test_map_column_comment_insert() -> None:
    old, new = "    x = 1", "    # x = 1"
    assert map_column(old, new, 6) == 8  # caret on "=" stays on "="
    assert map_column(old, new, 4) == 6  # caret before "x" stays before "x"
    assert map_column(old, new, 2) == 2  # inside indentation: unchanged
    assert map_column(old, new, 9) == 11  # end of line


def test_map_column_uncomment_delete() -> None:
    old, new = "    # x = 1", "    x = 1"
    assert map_column(old, new, 8) == 6
    assert map_column(old, new, 5) == 4  # inside the removed "# " → start of edit
    assert map_column(old, new, 4) == 4
    assert map_column(old, new, 1) == 1


def test_map_column_identical() -> None:
    assert map_column("abc", "abc", 2) == 2


def test_trailing_whitespace_ranges() -> None:
    data = b"a  \r\nb\t\nc \rd  "
    assert trailing_whitespace_ranges(data) == [(1, 3), (6, 7), (9, 10), (12, 14)]
    assert trailing_whitespace_ranges(b"clean\nlines\n") == []
    assert trailing_whitespace_ranges(b"") == []
    assert trailing_whitespace_ranges("ż  \n".encode()) == [(2, 4)]


def test_join_lines() -> None:
    assert join_lines("foo(  ", "    bar)") == "foo( bar)"
    assert join_lines("", "  x") == "x"
    assert join_lines("x", "") == "x"
