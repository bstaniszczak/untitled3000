"""Undo of the last multi-file edit (no wx, no I/O): the record and the safety check.

After a workspace edit of several files is applied the UI keeps a :class:`MultiEditRecord`.
Undoing it reverts **every** file (open tabs: their one undo step; files written on disk:
the original bytes) — but only when nothing it touched changed since, else nothing is
undone and the changed files are listed (all or nothing). :func:`check_undo` decides that
from the record and the state the caller reads *now* (:class:`FileState`):

* a file edited **in a tab** is unchanged while the tab is the same buffer with the same
  change counter;
* a file **written on disk** is unchanged while the blake2b hash of its bytes equals the one
  of the bytes written. If a tab was opened on it meanwhile, the tab's text (encoded as
  the file would be written) is compared instead, and the disk is not looked at.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from untitled3000.core.textfile import content_hash


@dataclass(frozen=True, slots=True)
class FileRecord:
    key: str  # path_key
    path: Path
    kind: Literal["tab", "disk"]
    before: bytes | None = None  # disk: the bytes before the edit (to write back)
    after_hash: bytes | None = None  # disk: content_hash of the bytes written
    buffer_id: int | None = None  # tab: its buffer id after the edit
    counter: int | None = None  # tab: its change counter after the edit


def tab_file(key: str, path: Path, buffer_id: int, counter: int) -> FileRecord:
    """A file edited in an open tab; ``counter`` is read right after the edit."""
    return FileRecord(key, path, "tab", buffer_id=buffer_id, counter=counter)


def disk_file(key: str, path: Path, before: bytes, written: bytes) -> FileRecord:
    """A closed file written on disk: its original bytes and the bytes written."""
    return FileRecord(key, path, "disk", before=before, after_hash=content_hash(written))


@dataclass(frozen=True, slots=True)
class MultiEditRecord:
    """An applied multi-file edit: what started it (``title``) and its files in order."""

    title: str
    files: tuple[FileRecord, ...]


@dataclass(frozen=True, slots=True)
class FileState:
    """What the caller sees now for one ``path_key``. ``tab``: ``(buffer id, change
    counter)`` of the open tab (None: not open). ``tab_hash``: ``content_hash`` of the
    tab's text as the file would be written. ``disk_hash``: ``content_hash`` of the file's
    bytes (None: unreadable / missing). Only the fields a record needs must be filled."""

    tab: tuple[int, int] | None = None
    tab_hash: bytes | None = None
    disk_hash: bytes | None = None


@dataclass(frozen=True, slots=True)
class UndoCheck:
    changed: tuple[Path, ...] = ()  # files that no longer hold what the edit left

    @property
    def ok(self) -> bool:
        return not self.changed


def check_undo(record: MultiEditRecord, current: Mapping[str, FileState]) -> UndoCheck:
    """Whether ``record`` may be undone: ``ok``, or the files changed since the edit.
    A key missing from ``current`` counts as changed."""
    changed: list[Path] = []
    for f in record.files:
        state = current.get(f.key)
        if state is None or not _unchanged(f, state):
            changed.append(f.path)
    return UndoCheck(tuple(changed))


def _unchanged(f: FileRecord, state: FileState) -> bool:
    if f.kind == "tab":
        return state.tab is not None and state.tab == (f.buffer_id, f.counter)
    if state.tab is not None:  # opened since: its text is what matters
        return state.tab_hash is not None and state.tab_hash == f.after_hash
    return state.disk_hash is not None and state.disk_hash == f.after_hash
