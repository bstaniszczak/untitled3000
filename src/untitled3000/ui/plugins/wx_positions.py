"""Character <-> UTF-8 byte offset conversion for the plugin API (``ui/plugins/wx_api.py``).

Positions: the API speaks *character* offsets, Scintilla UTF-8 *byte* offsets; the
conversion uses ``PositionRelative`` / ``CountCharacters`` (linear in the offset — fine
for v1, wxPython has no line character index).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from untitled3000 import api

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView


# -- positions -------------------------------------------------------------------------------
def to_byte(ed: EditorView, pos: int) -> int:
    if pos <= 0:
        return 0
    b = ed.PositionRelative(0, pos)
    return ed.GetLength() if b < 0 or (b == 0 and pos > 0) else b


def to_char(ed: EditorView, byte: int) -> int:
    byte = max(0, min(byte, ed.GetLength()))
    return ed.CountCharacters(0, byte)


def to_bytes(ed: EditorView, positions: Sequence[int]) -> list[int]:
    """:func:`to_byte` of many positions, in one pass: sorted, each step starts at the
    previous position instead of the start of the document (N hits cost one scan of the
    text, not N; W-24)."""
    out = [0] * len(positions)
    char = byte = 0  # the anchor: char offset ``char`` is byte offset ``byte``
    length = -1
    for i in sorted(range(len(positions)), key=lambda i: positions[i]):
        pos = positions[i]
        if pos <= 0:
            continue
        if pos != char:
            b = ed.PositionRelative(byte, pos - char)
            if b < 0 or b <= byte:  # past the end
                if length < 0:
                    length = ed.GetLength()
                b = length
            char, byte = pos, b
        out[i] = byte
    return out


def to_chars(ed: EditorView, offsets: Sequence[int]) -> list[int]:
    """:func:`to_char` of many byte offsets, in one pass (see :func:`to_bytes`)."""
    size = ed.GetLength()
    out = [0] * len(offsets)
    char = byte = 0
    for i in sorted(range(len(offsets)), key=lambda i: offsets[i]):
        b = max(0, min(offsets[i], size))
        if b != byte:
            char += ed.CountCharacters(byte, b)
            byte = b
        out[i] = char
    return out


def _int(what: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int, not {type(value).__name__}")
    return value


def _region(r: api.Region | tuple[int, int]) -> tuple[int, int]:
    return (r.a, r.b) if isinstance(r, api.Region) else (int(r[0]), int(r[1]))
