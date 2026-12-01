"""File watching (Plugin API 1.3.0): what :meth:`untitled3000.api.PluginContext.watch`
hands your function. Re-exported by :mod:`untitled3000.api`; author guide:
``docs/dev/plugins.md``, "File watching (API 1.3.0)".

This module is part of the plugin API contract (it imports only the standard library).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["MAX_WATCHES", "FileEvent", "FileEventKind"]

type FileEventKind = Literal["created", "modified", "deleted", "moved"]

MAX_WATCHES = 64
"""How many watches (:meth:`~untitled3000.api.PluginContext.watch`) one plugin may have at a
time; one more raises ``ValueError``."""


@dataclass(frozen=True, slots=True)
class FileEvent:
    """A change on disk, as one debounce window ended up (Added in API 1.3.0):

    * ``"created"`` — ``path`` exists now and did not before (also a file another program
      saved by writing a new file and renaming it over the old one when the old one's
      disappearance fell into an earlier batch);
    * ``"modified"`` — ``path`` existed before and still does, with other content (also: it
      was deleted and created again, e.g. an atomic save);
    * ``"deleted"`` — ``path`` is gone;
    * ``"moved"`` — ``path`` was renamed to ``dest`` (both inside the watch; a rename into or
      out of the watch is a ``"created"`` / ``"deleted"``). On macOS a rename may arrive as
      ``"deleted"`` + ``"created"`` (FSEvents does not always pair it), a changed file
      (created not long before, or replaced) as ``"created"`` and a file that came and went
      as ``"deleted"``.

    ``path`` and ``dest`` are absolute. A folder can appear too (its creation, deletion,
    rename — never "modified"), except for a lost-events notice: when the OS dropped events
    (a flood of changes) you get ``"modified"`` for the **folder** whose events were lost —
    read it again."""

    path: Path
    kind: FileEventKind
    dest: Path | None = None
