"""Column conversions between UTF-8 bytes (Scintilla) and LSP position encodings.

Scintilla addresses text in UTF-8 *bytes*; an LSP server counts ``character`` in the
negotiated ``positionEncoding``: ``"utf-8"`` (bytes), ``"utf-16"`` (code units, the LSP
default) or ``"utf-32"`` (code points). Conversions work on one *line* (a ``str``, normally
without its line terminator; a trailing terminator is tolerated and simply counted).

All functions clamp instead of raising: servers do send past-the-end columns (e.g. a range
ending at ``character = 2**31 - 1``), and a column that falls inside a multi-byte sequence or
a surrogate pair is rounded *down* to the start of that character.

Line terminators follow LSP and Scintilla: ``\\r\\n``, ``\\r`` and ``\\n`` — never
``str.splitlines`` (which also splits on ``\\x0b``, ``\\x0c``, ``\\u2028`` …).
"""

from __future__ import annotations

import re
from typing import Literal

type Encoding = Literal["utf-8", "utf-16", "utf-32"]

ENCODINGS: tuple[Encoding, ...] = ("utf-8", "utf-16", "utf-32")

LINE_BREAK = re.compile(r"\r\n|\r|\n")


def length(s: str, encoding: Encoding) -> int:
    """Length of ``s`` in units of ``encoding``."""
    if s.isascii() or encoding == "utf-32":
        return len(s)
    if encoding == "utf-8":
        return len(s.encode("utf-8", "surrogatepass"))
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def utf8_to_index(line: str, col: int) -> int:
    """UTF-8 byte column → index into ``line`` (code points), clamped, rounded down."""
    if col <= 0:
        return 0
    if line.isascii():
        return min(col, len(line))
    data = line.encode("utf-8", "surrogatepass")
    if col >= len(data):
        return len(line)
    return len(data[:col].decode("utf-8", "ignore"))


def index_to_units(line: str, index: int, encoding: Encoding) -> int:
    """Code point index into ``line`` → column in ``encoding`` units (clamped)."""
    index = max(0, min(index, len(line)))
    return length(line[:index], encoding)


def units_to_index(line: str, units: int, encoding: Encoding) -> int:
    """Column in ``encoding`` units → code point index into ``line`` (clamped, rounded down)."""
    if units <= 0:
        return 0
    if encoding == "utf-32" or line.isascii():
        return min(units, len(line))
    if encoding == "utf-8":
        return utf8_to_index(line, units)
    data = line.encode("utf-16-le", "surrogatepass")
    if units * 2 >= len(data):
        return len(line)
    cut = data[: units * 2]
    # A cut between the two halves of a surrogate pair: drop the lone high surrogate.
    last = int.from_bytes(cut[-2:], "little")
    if 0xD800 <= last <= 0xDBFF:
        cut = cut[:-2]
    return len(cut.decode("utf-16-le", "surrogatepass"))


def convert(line: str, col: int, src: Encoding, dst: Encoding) -> int:
    """Column in ``src`` units → column in ``dst`` units (clamped, rounded down)."""
    if line.isascii():
        return max(0, min(col, len(line)))
    return index_to_units(line, units_to_index(line, col, src), dst)


def from_utf8(line: str, col: int, encoding: Encoding) -> int:
    """UTF-8 byte column in ``line`` → column in ``encoding`` units."""
    return convert(line, col, "utf-8", encoding)


def to_utf8(line: str, units: int, encoding: Encoding) -> int:
    """Column in ``encoding`` units in ``line`` → UTF-8 byte column."""
    return convert(line, units, encoding, "utf-8")


def advance(line: int, col: int, text: str, encoding: Encoding = "utf-8") -> tuple[int, int]:
    """Position after ``text`` when it starts at ``(line, col)``; ``col`` in ``encoding`` units.

    Handles ``\\n``, ``\\r\\n`` and ``\\r`` line breaks.
    """
    breaks = len(LINE_BREAK.findall(text))
    if not breaks:
        return line, col + length(text, encoding)
    tail = max(text.rfind("\n"), text.rfind("\r")) + 1
    return line + breaks, length(text[tail:], encoding)


def split_lines(text: str) -> list[str]:
    """Lines of ``text`` without terminators; always at least one (possibly empty) line."""
    return LINE_BREAK.split(text)


def split_lines_keepends(text: str) -> list[str]:
    """Lines *with* terminators; the last element is the text after the last break
    (possibly empty), so ``"a\\n"`` → ``["a\\n", ""]`` and ``""`` → ``[""]``."""
    out: list[str] = []
    start = 0
    for m in LINE_BREAK.finditer(text):
        out.append(text[start : m.end()])
        start = m.end()
    out.append(text[start:])
    return out


def strip_eol(line: str) -> str:
    """``line`` without a trailing ``\\r\\n`` / ``\\r`` / ``\\n``."""
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\n", "\r")):
        return line[:-1]
    return line
