from __future__ import annotations

import random
import re

import pytest

from untitled3000.core import positions as P
from untitled3000.services.lsp.documents import DocumentMirror

ALPHABET = ["a", "b", " ", "ż", "ó", "😀", "\n", "\r", "\r\n", "x\n"]


def line_col(text: str, offset: int) -> tuple[int, int]:
    """Scintilla's (line, UTF-8 byte column) of a code point offset."""
    starts = [0] + [m.end() for m in re.finditer(r"\r\n|\r|\n", text)]
    line = max(i for i, s in enumerate(starts) if s <= offset)
    return line, len(text[starts[line] : offset].encode("utf-8"))


def apply_lsp(
    text: str, start: tuple[int, int], end: tuple[int, int], new: str, enc: P.Encoding
) -> str:
    """Reference LSP edit on ``text`` (positions in ``enc`` units)."""
    starts = [0] + [m.end() for m in re.finditer(r"\r\n|\r|\n", text)]
    lines = P.split_lines(text)

    def off(pos: tuple[int, int]) -> int:
        ln, col = pos
        if ln >= len(lines):
            return len(text)
        return starts[ln] + P.units_to_index(lines[ln], col, enc)

    return text[: off(start)] + new + text[off(end) :]


def test_basic_edits() -> None:
    m = DocumentMirror("ab\ncd")
    assert m.line_count == 2 and m.line(1) == "cd" and m.line(2) is None
    ch = m.apply(0, 1, "b\nc", "X")
    assert ch is not None and m.text == "aXd"
    assert ch.range("utf-16") == ((0, 1), (1, 1))
    assert m.apply(0, 0, "zz", "") is None  # mismatch
    assert m.apply(5, 0, "", "x") is None  # no such line
    assert m.apply(0, 99, "", "x") is None  # past the line end
    assert m.text == "aXd"


def test_column_inside_a_multibyte_character_is_rejected() -> None:
    m = DocumentMirror("żx")
    assert m.apply(0, 1, "", "a") is None
    assert m.apply(0, 2, "x", "y") is not None
    assert m.text == "ży"


def test_crlf_split_and_join_widen_the_range() -> None:
    m = DocumentMirror("a\r\nb")
    ch = m.apply(0, 1, "\r", "")  # leaves "a\nb": the range must cover the whole CRLF
    assert ch is not None and m.text == "a\nb"
    assert (ch.deleted, ch.inserted) == ("\r\n", "\n")
    assert ch.range("utf-16") == ((0, 1), (1, 0))
    m = DocumentMirror("a\r\nb")
    ch = m.apply(0, 2, "\n", "")  # between CR and LF
    assert ch is not None and m.text == "a\rb"
    assert (ch.deleted, ch.inserted) == ("\r\n", "\r")
    m = DocumentMirror("a\r\nb")
    ch = m.apply(0, 2, "", "x")
    assert ch is not None and m.text == "a\rx\nb" and m.line_count == 3
    assert ch.range("utf-8") == ((0, 1), (1, 0))
    m = DocumentMirror("a\rb")
    assert m.apply(1, 0, "", "\n") is not None
    assert m.text == "a\r\nb" and m.line_count == 2


@pytest.mark.parametrize("seed", range(40))
def test_random_edits_match_a_reference(seed: int) -> None:
    rnd = random.Random(seed)
    text = "".join(rnd.choice(ALPHABET) for _ in range(rnd.randint(0, 30)))
    mirror = DocumentMirror(text)
    shadow = {enc: text for enc in P.ENCODINGS}  # replayed through the LSP ranges
    for _ in range(40):
        a = rnd.randint(0, len(text))
        b = rnd.randint(a, min(len(text), a + 6))
        inserted = "".join(rnd.choice(ALPHABET) for _ in range(rnd.randint(0, 3)))
        line, col = line_col(text, a)
        deleted = text[a:b]
        ch = mirror.apply(line, col, deleted, inserted)
        assert ch is not None, (text, a, b)
        text = text[:a] + inserted + text[b:]
        assert mirror.text == text
        for enc in P.ENCODINGS:
            start, end = ch.range(enc)
            shadow[enc] = apply_lsp(shadow[enc], start, end, ch.inserted, enc)
            assert shadow[enc] == text, (enc, ch)
        lines = P.split_lines(text)
        assert mirror.line_count == len(lines)
        assert [mirror.line(i) for i in range(len(lines))] == lines
