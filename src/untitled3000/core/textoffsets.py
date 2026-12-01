"""Style runs of one line: from Scintilla's UTF-8 bytes to UTF-16 code units (the diff page).

Scintilla styles text per **UTF-8 byte**; the diff view's page indexes JavaScript strings in
**UTF-16 code units**. A *run* is ``(start, length, style)`` over one line's text (no EOL):

* :func:`runs_from_styles` — the runs of equal style in a line's per-byte style numbers
  (what ``GetStyledText`` yields for the line, style bytes only);
* :func:`utf8_runs_to_utf16` — converts byte runs to code-unit runs for the line's ``str``.
  Offsets that fall inside a multi-byte character round down to its start; runs past the
  end are clamped; runs that become empty are dropped.

ASCII lines (the common case) are a fast path: bytes, characters and code units coincide.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Sequence

type Run = tuple[int, int, int]  # (start, length, style)


def runs_from_styles(styles: Sequence[int]) -> list[Run]:
    """Collapse per-byte style numbers into runs ``(byte_start, byte_len, style)``."""
    out: list[Run] = []
    start = 0
    n = len(styles)
    while start < n:
        style = styles[start]
        end = start + 1
        while end < n and styles[end] == style:
            end += 1
        out.append((start, end - start, style))
        start = end
    return out


def utf8_runs_to_utf16(text: str, runs: Iterable[Sequence[int]]) -> list[Run]:
    """Byte runs ``(byte_start, byte_len, style)`` of ``text`` → UTF-16 runs."""
    if text.isascii():
        n = len(text)
        out: list[Run] = []
        for start, length, style in runs:
            s = min(max(start, 0), n)
            e = min(max(start + length, s), n)
            if e > s:
                out.append((s, e - s, style))
        return out
    byte_pos = [0]  # UTF-8 offset of every character start (+ the end)
    unit_pos = [0]  # UTF-16 offset of the same positions
    b = u = 0
    for ch in text:
        o = ord(ch)
        b += 1 if o < 0x80 else 2 if o < 0x800 else 3 if o < 0x10000 else 4
        u += 2 if o >= 0x10000 else 1
        byte_pos.append(b)
        unit_pos.append(u)

    def units(offset: int) -> int:
        if offset <= 0:
            return 0
        return unit_pos[bisect.bisect_right(byte_pos, offset) - 1]

    out = []
    for start, length, style in runs:
        s = units(start)
        e = units(start + length)
        if e > s:
            out.append((s, e - s, style))
    return out
