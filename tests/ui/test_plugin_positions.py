"""Plugin API position conversion (char <-> UTF-8 byte), batch versus one at a time (W-24)."""

from __future__ import annotations

import random
from typing import Any

from untitled3000.ui.plugins.wx_api import to_byte, to_bytes, to_char, to_chars


class FakeEditor:
    """The Scintilla calls the converters use, over a str (positions are UTF-8 bytes)."""

    def __init__(self, text: str) -> None:
        self.data = text.encode("utf-8")
        self.calls = 0

    def GetLength(self) -> int:
        return len(self.data)

    def PositionRelative(self, pos: int, n: int) -> int:
        self.calls += 1
        at = pos
        for _ in range(n):
            if at >= len(self.data):
                return 0
            at += 1
            while at < len(self.data) and (self.data[at] & 0xC0) == 0x80:
                at += 1
        return at

    def CountCharacters(self, start: int, end: int) -> int:
        return sum(1 for b in self.data[start:end] if (b & 0xC0) != 0x80)


def test_batch_matches_single_conversions() -> None:
    ed: Any = FakeEditor("ab\u0105\u0107 \U0001f600 x\n" * 40)
    rng = random.Random(7)
    total = len(ed.data.decode("utf-8"))
    chars = [rng.randint(-3, total + 5) for _ in range(200)]
    assert to_bytes(ed, chars) == [to_byte(ed, c) for c in chars]
    offsets = [rng.randint(-3, len(ed.data) + 5) for _ in range(200)]
    assert to_chars(ed, offsets) == [to_char(ed, b) for b in offsets]


def test_batch_edge_cases() -> None:
    ed: Any = FakeEditor("")
    assert to_bytes(ed, []) == []
    assert to_bytes(ed, [0, 5]) == [0, 0]
    assert to_chars(ed, [0, 3]) == [0, 0]
