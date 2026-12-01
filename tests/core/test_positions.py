from __future__ import annotations

import pytest

from untitled3000.core import positions as P

# "zażółć 😀 x": Polish letters are 2 UTF-8 bytes / 1 UTF-16 unit, the emoji is
# 4 UTF-8 bytes / 2 UTF-16 units (surrogate pair) / 1 code point.
LINE = "zażółć 😀 x"


def test_length_per_encoding() -> None:
    assert P.length(LINE, "utf-32") == 10
    assert P.length(LINE, "utf-16") == 11
    assert P.length(LINE, "utf-8") == len(LINE.encode("utf-8")) == 17
    assert P.length("abc", "utf-16") == 3


@pytest.mark.parametrize(
    ("utf8", "utf16", "utf32"),
    [
        (0, 0, 0),
        (2, 2, 2),  # "za"
        (4, 3, 3),  # "zaż"
        (11, 7, 7),  # "zażółć "
        (15, 9, 8),  # after the emoji
        (17, 11, 10),  # end of line
    ],
)
def test_round_trip_on_character_boundaries(utf8: int, utf16: int, utf32: int) -> None:
    assert P.from_utf8(LINE, utf8, "utf-16") == utf16
    assert P.from_utf8(LINE, utf8, "utf-32") == utf32
    assert P.from_utf8(LINE, utf8, "utf-8") == utf8
    assert P.to_utf8(LINE, utf16, "utf-16") == utf8
    assert P.to_utf8(LINE, utf32, "utf-32") == utf8
    assert P.to_utf8(LINE, utf8, "utf-8") == utf8
    assert P.convert(LINE, utf16, "utf-16", "utf-32") == utf32


def test_mid_character_columns_round_down() -> None:
    assert P.from_utf8(LINE, 3, "utf-16") == 2  # inside "ż"
    assert P.from_utf8(LINE, 13, "utf-16") == 7  # inside the emoji
    assert P.to_utf8(LINE, 8, "utf-16") == 11  # between the two surrogates
    assert P.units_to_index(LINE, 8, "utf-16") == 7
    assert P.to_utf8(LINE, 13, "utf-8") == 11  # utf-8 → utf-8 also snaps to a boundary


def test_out_of_range_columns_are_clamped() -> None:
    assert P.to_utf8(LINE, 2**31 - 1, "utf-16") == 17
    assert P.from_utf8(LINE, 999, "utf-32") == 10
    assert P.to_utf8(LINE, -5, "utf-16") == 0
    assert P.to_utf8("abc", 99, "utf-16") == 3
    assert P.from_utf8("", 4, "utf-16") == 0


def test_utf8_to_index() -> None:
    assert P.utf8_to_index(LINE, 4) == 3
    assert P.utf8_to_index(LINE, 5) == 3
    assert P.utf8_to_index(LINE, 100) == len(LINE)
    assert P.index_to_units(LINE, 8, "utf-8") == 15


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", (3, 5)),
        ("abc", (3, 8)),
        ("ż", (3, 7)),
        ("a\nbc", (4, 2)),
        ("a\r\nbc", (4, 2)),
        ("a\rbc", (4, 2)),
        ("\r\n\r\n", (5, 0)),
        ("x\n\rż", (5, 2)),  # "\n\r" is two breaks
    ],
)
def test_advance_utf8(text: str, expected: tuple[int, int]) -> None:
    assert P.advance(3, 5, text) == expected


def test_advance_in_other_encodings() -> None:
    assert P.advance(0, 1, "😀", "utf-16") == (0, 3)
    assert P.advance(0, 1, "😀", "utf-32") == (0, 2)
    assert P.advance(0, 1, "😀", "utf-8") == (0, 5)
    assert P.advance(0, 1, "a\n😀ż", "utf-16") == (1, 3)


def test_split_lines() -> None:
    assert P.split_lines("") == [""]
    assert P.split_lines("a\r\nb\rc\nd") == ["a", "b", "c", "d"]
    assert P.split_lines("a\n") == ["a", ""]
    assert P.split_lines("a\x0cb\u2028c") == ["a\x0cb\u2028c"]  # only CR/LF break lines
    assert P.split_lines_keepends("a\r\nb\rc\n") == ["a\r\n", "b\r", "c\n", ""]
    assert P.split_lines_keepends("") == [""]


def test_strip_eol() -> None:
    assert P.strip_eol("a\r\n") == "a"
    assert P.strip_eol("a\r") == "a"
    assert P.strip_eol("a\n") == "a"
    assert P.strip_eol("a") == "a"


def test_line_columns_agree_with_convert() -> None:
    import random

    rnd = random.Random(7)
    alphabet = ["a", " ", "ż", "ó", "€", "中", "😀", "𝄞"]
    for _ in range(200):
        line = "".join(rnd.choice(alphabet) for _ in range(rnd.randrange(0, 40)))
        cols = P.LineColumns(line)
        for src in P.ENCODINGS:
            top = P.length(line, src) + 3
            for col in range(-1, top):
                for dst in P.ENCODINGS:
                    assert cols.convert(col, src, dst) == P.convert(line, col, src, dst), (
                        line,
                        col,
                        src,
                        dst,
                    )
