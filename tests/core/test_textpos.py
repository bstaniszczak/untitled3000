from __future__ import annotations

from untitled3000.core.textpos import (
    LineIndex,
    Pos,
    Span,
    advance,
    pos_from_lsp,
    pos_to_lsp,
    span_from_lsp,
    span_to_lsp,
    to_offset,
)


def test_pos_and_span_order() -> None:
    assert Pos(1, 4) < Pos(2, 0) < Pos(2, 1)
    s = Span(Pos(1, 2), Pos(3, 0))
    assert s.contains(Pos(3, 0))
    assert not s.contains(Pos(3, 0), inclusive_end=False)
    assert s.contains_span(Span(Pos(1, 2), Pos(2, 9)))
    assert not s.empty and Span(Pos(1, 1), Pos(1, 1)).empty


def test_from_lsp_normalises() -> None:
    r = {"start": {"line": 3, "character": 5}, "end": {"line": 1, "character": 0}}
    assert span_from_lsp(r) == Span(Pos(1, 0), Pos(3, 5))
    assert pos_from_lsp(None) == Pos(0, 0)
    assert span_to_lsp(Span(Pos(1, 2), Pos(3, 4)))["end"] == pos_to_lsp(Pos(3, 4))


def test_line_index_mixed_eols() -> None:
    li = LineIndex("ab\r\ncd\ref\ngh")
    assert li.line_count == 4
    assert [li.line_text(i) for i in range(4)] == ["ab", "cd", "ef", "gh"]
    assert li.line_start(1) == 4 and li.line_end(0) == 2
    assert LineIndex("a\n").line_count == 2
    assert LineIndex("").line_count == 1


def test_offset_clamping_and_multibyte() -> None:
    text = "zażółć\nx😀y\n"
    li = LineIndex(text)
    # past line end -> line end (before EOL); past last line -> document end
    assert li.offset(Pos(0, 99)) == len("zażółć".encode())
    assert li.offset(Pos(99, 0)) == len(text.encode())
    # column inside the emoji snaps back to its first byte
    assert li.offset(Pos(1, 3)) == li.line_start(1) + 1
    assert to_offset(li, Pos(1, 3)) == li.line_start(1) + 3  # protocol version: no snapping
    off = li.offset(Pos(1, 5))
    assert li.position(off) == Pos(1, 5)
    assert li.position(10_000) == Pos(2, 0)


def test_advance() -> None:
    assert advance(Pos(2, 3), "ł") == Pos(2, 5)
    assert advance(Pos(2, 3), "a\r\nbę") == Pos(3, 3)
    assert advance(Pos(0, 0), "\n") == Pos(1, 0)
    assert advance(Pos(0, 0), "a\rb") == Pos(1, 1)
