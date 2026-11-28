"""Reload policy for externally changed files and caret/scroll line mapping (ARCHITECTURE §9a).

Pure functions, no I/O except :func:`file_hash`:

* :func:`decide` — what to do with a buffer when the watcher reports an event for its file:
  clean buffer + changed file → ``RELOAD`` (silently), dirty buffer + changed file →
  ``CONFLICT`` (never overwrite either side), file gone → ``DELETED`` (keep the tab and its
  contents). An event whose ``(mtime_ns, size)`` equals what the buffer already knows → ``NONE``
  (e.g. our own save).
* Content-hash tie-breaker: on file systems with coarse mtime (FAT/exFAT: 2 s, some SMB
  servers) a rewrite of the same size within the same tick is invisible to ``mtime + size``.
  :func:`mtime_ambiguous` tells when the known snapshot is too fresh to trust; then compare
  :func:`content_hash` of the loaded bytes with :func:`file_hash` of the disk file and pass both
  to :func:`decide`.
* :class:`LineMap` / :func:`map_line` — map line numbers of the old text to the new text with
  :mod:`difflib` so carets, selections, the first visible line and folds stay on the "same"
  line after a reload.
"""

from __future__ import annotations

import bisect
import difflib
import hashlib
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path

from untitled3000.core.watch import Changed, Created, Deleted, WatchEvent

COARSE_MTIME_NS = 2_000_000_000  # FAT/exFAT write-time resolution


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


def mtime_ambiguous(
    mtime_ns: int, observed_at_ns: int, *, granularity_ns: int = COARSE_MTIME_NS
) -> bool:
    """True if a snapshot taken at ``observed_at_ns`` (``time.time_ns()``) of a file with
    ``mtime_ns`` could miss a later same-size write that keeps the same mtime tick.

    That is the case when the file was modified within ``granularity_ns`` before the snapshot
    (or the clocks disagree and the mtime lies in the future).
    """
    return observed_at_ns - mtime_ns < granularity_ns


def content_hash(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest()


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
        # Trim the common prefix/suffix first: cheap, and keeps difflib's quadratic worst case
        # confined to the region that actually changed.
        n = min(len(old_lines), len(new_lines))
        pre = 0
        while pre < n and old_lines[pre] == new_lines[pre]:
            pre += 1
        suf = 0
        while suf < n - pre and old_lines[-1 - suf] == new_lines[-1 - suf]:
            suf += 1
        old_mid = old_lines[pre : len(old_lines) - suf]
        new_mid = new_lines[pre : len(new_lines) - suf]
        blocks: list[tuple[str, int, int, int, int]] = []
        if pre:
            blocks.append(("equal", 0, pre, 0, pre))
        if old_mid or new_mid:
            sm = difflib.SequenceMatcher(None, old_mid, new_mid, autojunk=len(old_mid) > 2000)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                blocks.append((tag, i1 + pre, i2 + pre, j1 + pre, j2 + pre))
        if suf:
            o, w = len(old_lines) - suf, len(new_lines) - suf
            blocks.append(("equal", o, o + suf, w, w + suf))
        # only blocks that cover old lines can contain a queried line
        self._blocks = [b for b in blocks if b[2] > b[1]]
        self._starts = [b[1] for b in self._blocks]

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


def map_line(old_lines: Sequence[str], new_lines: Sequence[str], line: int) -> int:
    """Map one 0-based line (see :class:`LineMap`; build a ``LineMap`` to map many)."""
    return LineMap(old_lines, new_lines)(line)
