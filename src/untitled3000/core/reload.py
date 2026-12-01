"""Reload policy for externally changed files and caret/scroll line mapping (ARCHITECTURE §9a).

Pure functions, no I/O except :func:`file_hash`:

* :func:`decide` — what to do with a buffer when the watcher reports an event for its file:
  clean buffer + changed file → ``RELOAD`` (silently), dirty buffer + changed file →
  ``CONFLICT`` (never overwrite either side), file gone → ``DELETED`` (keep the tab and its
  contents). An event whose ``(mtime_ns, size)`` equals what the buffer already knows → ``NONE``
  (e.g. our own save).
* Content-hash tie-breaker: on file systems with coarse mtime (FAT/exFAT: 2 s, some SMB
  servers) a rewrite of the same size within the same tick is invisible to ``mtime + size``.
  :func:`mtime_ambiguous` tells when the known snapshot is too fresh to trust; the loader
  then keeps :func:`content_hash` of the loaded bytes (``LoadedText.digest``) and the editor,
  once the tick is over, compares it with :func:`file_hash` of the disk file, passing both to
  :func:`decide` (``MainFrame._recheck_fresh_load``).
* :class:`LineMap` / :func:`map_line` — map line numbers of the old text to the new text
  (:func:`untitled3000.core.line_changes.diff_blocks`, the gutter's line diff) so carets,
  selections, the first visible line and folds stay on the "same" line after a reload.
  Build it off the GUI thread for big files: :func:`line_map_for` takes the two texts.
"""

from __future__ import annotations

import bisect
import hashlib
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path

from untitled3000.core.line_changes import diff_blocks
from untitled3000.core.textfile import COARSE_MTIME_NS, content_hash, mtime_ambiguous
from untitled3000.core.watch import Changed, Created, Deleted, WatchEvent

__all__ = [
    "COARSE_MTIME_NS",
    "LineMap",
    "ReloadAction",
    "content_hash",
    "decide",
    "file_hash",
    "line_map_for",
    "map_line",
    "mtime_ambiguous",
]


class ReloadAction(StrEnum):
    NONE = "none"
    RELOAD = "reload"
    CONFLICT = "conflict"
    DELETED = "deleted"


def decide(
    dirty: bool,
    known_mtime_ns: int | None,
    known_size: int | None,
    event: WatchEvent,
    *,
    known_hash: bytes | None = None,
    disk_hash: bytes | None = None,
) -> ReloadAction:
    """Reload decision for one buffer.

    ``known_*`` describe the disk file as the buffer last saw it (load or save); ``None`` when
    the buffer has never been on disk or the file was deleted. If both hashes are given they
    override the ``mtime + size`` comparison (equal content → ``NONE`` even after a ``touch``;
    different content → change even when mtime/size match).
    """
    if isinstance(event, Deleted):
        return ReloadAction.DELETED
    assert isinstance(event, Changed | Created)
    if known_hash is not None and disk_hash is not None:
        changed = known_hash != disk_hash
    else:
        changed = (known_mtime_ns, known_size) != (event.mtime_ns, event.size)
    if not changed:
        return ReloadAction.NONE
    return ReloadAction.CONFLICT if dirty else ReloadAction.RELOAD


def file_hash(path: Path, *, chunk: int = 1 << 20) -> bytes:
    """Hash of the file's bytes (blocking: call from the executor for network paths)."""
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.digest()


class LineMap:
    """Maps 0-based line numbers of ``old_lines`` to ``new_lines``.

    Unchanged lines map exactly; a line inside a replaced block maps to the same offset in the
    replacement (clamped to it); a line inside a deleted block maps to the line that now follows
    the deletion. Results are always valid indexes of ``new_lines`` (0 for an empty text).
    Build once per reload and map every caret/selection/fold/scroll line with it.
    """

    __slots__ = ("_blocks", "_new_len", "_old_len", "_starts")

    def __init__(self, old_lines: Sequence[str], new_lines: Sequence[str]) -> None:
        self._old_len = len(old_lines)
        self._new_len = len(new_lines)
        # diff_blocks (unique-line anchors, common prefix / suffix first) instead of
        # difflib.SequenceMatcher: near-linear on real files, where difflib took seconds
        # for a 1 MB file with many repeated lines (blank lines, "return", braces)
        blocks: list[tuple[str, int, int, int, int]] = []
        i = j = 0
        for i1, i2, j1, j2 in diff_blocks(old_lines, new_lines):
            if i1 > i:
                blocks.append(("equal", i, i1, j, j1))
            if i2 > i1:  # pure inserts cover no old line: never queried
                blocks.append(("replace" if j2 > j1 else "delete", i1, i2, j1, j2))
            i, j = i2, j2
        if i < self._old_len:
            blocks.append(("equal", i, self._old_len, j, self._new_len))
        self._blocks = blocks
        self._starts = [b[1] for b in blocks]

    def __call__(self, line: int) -> int:
        if self._new_len == 0:
            return 0
        if self._old_len == 0:
            return 0
        line = max(0, min(line, self._old_len - 1))
        idx = bisect.bisect_right(self._starts, line) - 1
        tag, i1, _i2, j1, j2 = self._blocks[idx]
        if tag == "equal":
            out = j1 + (line - i1)
        elif tag == "replace":
            out = j1 + min(line - i1, j2 - j1 - 1)
        else:  # delete: the line now following the removed block
            out = j1
        return max(0, min(out, self._new_len - 1))


def line_map_for(old_text: str, new_text: str) -> LineMap:
    """:class:`LineMap` of two whole texts (``\\n``-separated, as the editor holds them);
    pure, safe in a worker thread."""
    return LineMap(old_text.split("\n"), new_text.split("\n"))


def map_line(old_lines: Sequence[str], new_lines: Sequence[str], line: int) -> int:
    """Map one 0-based line (see :class:`LineMap`; build a ``LineMap`` to map many)."""
    return LineMap(old_lines, new_lines)(line)
