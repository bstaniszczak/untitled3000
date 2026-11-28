"""Text mirror of an open document, fed with Scintilla-style edits.

The UI reports every modification as ``(line, UTF-8 byte column, deleted text, inserted
text)``. :class:`DocumentMirror` applies it to its own copy of the text — verifying that
``deleted`` really is what is there — so the LSP layer can

* convert positions between UTF-8 and the server's encoding (needs the line text),
* send full text to servers that only support full sync,
* describe each edit as an LSP range in any encoding (:class:`Change`), computed against
  the text *before* the edit, which is what incremental ``didChange`` needs.

Storage is a list of lines that keep their terminators (the last one has none, possibly
empty), so an edit touches only a few list items. Line breaks are ``\\r\\n``, ``\\r`` or
``\\n`` like in Scintilla and LSP.
"""

from __future__ import annotations

from dataclasses import dataclass

from untitled3000.core import positions as P
from untitled3000.core.positions import Encoding


@dataclass(frozen=True, slots=True)
class Change:
    """One applied edit, able to express its range in any position encoding."""

    line: int
    prefix: str  # text of ``line`` before the edit start (needed for non-UTF-8 columns)
    deleted: str
    inserted: str

    def range(self, encoding: Encoding) -> tuple[tuple[int, int], tuple[int, int]]:
        start_col = P.length(self.prefix, encoding)
        end = P.advance(self.line, start_col, self.deleted, encoding)
        return (self.line, start_col), end


class DocumentMirror:
    def __init__(self, text: str = "") -> None:
        self._lines = P.split_lines_keepends(text)
        self._text: str | None = text

    @property
    def text(self) -> str:
        if self._text is None:
            self._text = "".join(self._lines)
        return self._text

    @property
    def line_count(self) -> int:
        return len(self._lines)

    def line(self, n: int) -> str | None:
        """Line ``n`` without its terminator, or ``None`` past the end."""
        if 0 <= n < len(self._lines):
            return P.strip_eol(self._lines[n])
        return None

    def set_text(self, text: str) -> None:
        self._lines = P.split_lines_keepends(text)
        self._text = text

    def apply(self, line: int, col: int, deleted: str, inserted: str) -> Change | None:
        """Apply an edit at UTF-8 ``(line, col)``. ``None`` (and no change) if the position is
        invalid or ``deleted`` does not match the mirror — the caller is then out of sync."""
        lines = self._lines
        if not 0 <= line < len(lines) or col < 0:
            return None
        cur = lines[line]
        idx = P.utf8_to_index(cur, col)
        if P.index_to_units(cur, idx, "utf-8") != col:
            return None  # past the end of the line or inside a multi-byte character
        # Re-split a window that includes the previous and the next line, so CR/LF pairs
        # that the edit joins or separates come out right.
        first = line - 1 if line > 0 else line
        start = (len(lines[first]) if first < line else 0) + idx
        need = start + len(deleted)
        last = line
        size = sum(len(lines[i]) for i in range(first, line + 1))
        while size < need and last + 1 < len(lines):
            last += 1
            size += len(lines[last])
        if size < need:
            return None
        stop = min(last + 2, len(lines))  # one unmodified line after the edit
        segment = "".join(lines[first:stop])
        if segment[start:need] != deleted:
            return None
        new = P.split_lines_keepends(segment[:start] + inserted + segment[need:])
        if stop < len(lines):
            new.pop()  # the window ends with a line break: drop the empty remainder
        lines[first:stop] = new
        self._text = None
        # A position between the CR and LF of a CRLF has no LSP (line, character): widen the
        # change to cover the whole pair (same resulting text).
        if 0 < start < len(segment) and segment[start - 1] == "\r" and segment[start] == "\n":
            start, idx = start - 1, idx - 1
            deleted, inserted = "\r" + deleted, "\r" + inserted
        if 0 < need < len(segment) and segment[need - 1] == "\r" and segment[need] == "\n":
            deleted, inserted = deleted + "\n", inserted + "\n"
        return Change(line, cur[:idx], deleted, inserted)
