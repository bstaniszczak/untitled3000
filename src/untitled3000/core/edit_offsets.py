"""Character offsets of edits without scanning the document (no wx).

Plugins speak character offsets, Scintilla UTF-8 byte offsets; the conversion
(``CountCharacters(0, byte)``) is linear in the position. For ``text_edited`` (one event per
edit, API 1.7.0) that would make every key in a big file cost O(size). :class:`EditOffsets`
keeps a few **anchors** (a byte offset and the character offset of the same place: the end of
a recent edit, at most :data:`MAX_ANCHORS`, least recently used dropped first) and counts only
the characters between the nearest anchor at or below the edit and the edit.

What holds: an edit that starts where an earlier edit ended (typing, backspace, delete next
to it) counts nothing, and so does each caret of a multi-caret edit while it keeps typing
(every caret has its own anchor; an edit shifts the anchors after it). What costs a count of
the distance (in bytes, from the nearest anchor below, or from the start of the document when
there is none): the first edit after listening starts or after a file load, an edit at a new
place far from every anchor (a jump), and more than :data:`MAX_ANCHORS` carets typing at once
(each key then counts the gap to the previous caret's anchor).

Every edit must be reported in order, **after** it was made: ``count(a, b)`` is the number of
characters of the document *as it is then* between byte offsets ``a <= b``.
"""

from __future__ import annotations

from collections.abc import Callable

type Count = Callable[[int, int], int]

MAX_ANCHORS = 8


class EditOffsets:
    """The character offset of each edit of one document, kept incrementally."""

    __slots__ = ("_anchors",)

    def __init__(self) -> None:
        # (byte offset, character offset) of the same place, least recently used first
        self._anchors: list[tuple[int, int]] = []

    def reset(self) -> None:
        """Forget the anchors: edits were made that were not reported (a file load, ...)."""
        self._anchors = []

    def _locate(self, count: Count, byte: int) -> int:
        """The character offset of ``byte`` (text before it unchanged), from the nearest
        anchor at or below it (the start of the document is always one)."""
        base = (0, 0)
        for a in self._anchors:
            if base[0] <= a[0] <= byte:
                base = a
        return base[1] + (count(base[0], byte) if byte > base[0] else 0)

    def _remember(self, anchor: tuple[int, int], byte: int) -> None:
        # the caret that made this edit has moved on: its anchor (at the edit) goes; an anchor
        # further below belongs to another caret and stays
        kept = [a for a in self._anchors if a[0] not in (byte, anchor[0])]
        kept.append(anchor)
        self._anchors = kept[-MAX_ANCHORS:]

    def insert(self, count: Count, byte: int, nbytes: int, nchars: int) -> int:
        """Text of ``nbytes`` bytes / ``nchars`` characters was inserted at ``byte``; returns
        the character offset of ``byte`` (where the text starts)."""
        self._anchors = [
            (a[0] + nbytes, a[1] + nchars) if a[0] > byte else a for a in self._anchors
        ]
        pos = self._locate(count, byte)
        self._remember((byte + nbytes, pos + nchars), byte)
        return pos

    def delete(self, count: Count, byte: int, nbytes: int, nchars: int | None) -> int:
        """``nbytes`` bytes (``nchars`` characters; None: not known) were deleted at ``byte``;
        returns the character offset of ``byte``."""
        end = byte + nbytes
        moved: list[tuple[int, int]] = []
        for a in self._anchors:
            if a[0] <= byte:
                moved.append(a)
            elif a[0] >= end and nchars is not None:
                moved.append((a[0] - nbytes, a[1] - nchars))
            # else: inside the deleted text (or its size in characters is unknown): dropped
        self._anchors = moved
        pos = self._locate(count, byte)
        self._remember((byte, pos), byte)
        return pos
