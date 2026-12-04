"""Character offsets of edits without scanning the document (no wx).

Plugins speak character offsets, Scintilla UTF-8 byte offsets; the conversion
(``CountCharacters(0, byte)``) is linear in the position. For ``text_edited`` (one event per
edit, API 1.7.0) that would make every key in a big file cost O(size). :class:`EditOffsets`
keeps one **anchor** (a byte offset and the character offset of the same place: the end of
the last edit) and counts only the characters between the anchor and the next edit. Typing
(each edit starts where the last one ended) and backspace / delete next to it cost O(1); a
jump far away costs one count of the distance, and the first edit after a reset (nobody
saw the document change before) one count from the start.

Every edit must be reported in order, **after** it was made: ``count(a, b)`` is the number of
characters of the document *as it is then* between byte offsets ``a <= b``.
"""

from __future__ import annotations

from collections.abc import Callable

type Count = Callable[[int, int], int]


class EditOffsets:
    """The character offset of each edit of one document, kept incrementally."""

    __slots__ = ("_anchor",)

    def __init__(self) -> None:
        self._anchor: tuple[int, int] | None = None  # (byte offset, character offset)

    def reset(self) -> None:
        """Forget the anchor: edits were made that were not reported (a file load, ...)."""
        self._anchor = None

    def insert(self, count: Count, byte: int, nbytes: int, nchars: int) -> int:
        """Text of ``nbytes`` bytes / ``nchars`` characters was inserted at ``byte``; returns
        the character offset of ``byte`` (where the text starts)."""
        a = self._anchor
        if a is None:
            pos = count(0, byte) if byte > 0 else 0
        elif a[0] <= byte:
            pos = a[1] + (count(a[0], byte) if byte > a[0] else 0)
        else:  # the anchor was after the edit: its text moved by nbytes
            pos = a[1] - count(byte + nbytes, a[0] + nbytes)
        self._anchor = (byte + nbytes, pos + nchars)
        return pos

    def delete(self, count: Count, byte: int, nbytes: int, nchars: int | None) -> int:
        """``nbytes`` bytes (``nchars`` characters; None: not known) were deleted at ``byte``;
        returns the character offset of ``byte``."""
        a = self._anchor
        if a is None:
            pos = count(0, byte) if byte > 0 else 0
        elif a[0] <= byte:
            pos = a[1] + (count(a[0], byte) if byte > a[0] else 0)
        elif nchars is not None and a[0] >= byte + nbytes:
            # the anchor was after the deleted text: [byte, anchor) held it plus the rest
            pos = a[1] - nchars - (count(byte, a[0] - nbytes) if a[0] - nbytes > byte else 0)
        else:  # the anchor was inside the deleted text: count again
            pos = count(0, byte) if byte > 0 else 0
        self._anchor = (byte, pos)
        return pos
