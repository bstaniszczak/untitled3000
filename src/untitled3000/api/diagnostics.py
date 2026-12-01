"""Diagnostics of a plugin (Plugin API 1.3.0) — re-exported by ``untitled3000.api``; see
:meth:`untitled3000.api.PluginContext.diagnostics`."""

from __future__ import annotations

import abc
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from untitled3000.api import Region, View

__all__ = ["Diagnostic", "DiagnosticCollection", "DiagnosticSeverity"]

type DiagnosticSeverity = Literal["error", "warning", "info", "hint"]


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """A problem to show in a file, like a language server's: a squiggle under ``region``
    (character offsets into the target's text) or under a whole ``line`` (0-based, from its
    first non-blank character) — give one of them. ``severity``: ``"error"`` /
    ``"warning"`` (red / yellow squiggle and a gutter dot), ``"info"`` / ``"hint"`` (dotted,
    no gutter dot for hints). ``source`` (default: the collection's name) and ``code`` are
    shown in the hover and the Problems pane as ``source(code)``. Checked when you pass it
    to :meth:`DiagnosticCollection.set`. Added in API 1.3.0."""

    message: str
    severity: DiagnosticSeverity = "error"
    region: Region | None = None
    line: int | None = None
    source: str | None = None
    code: str | int | None = None


class DiagnosticCollection(abc.ABC):
    """A named set of your plugin's diagnostics (:meth:`PluginContext.diagnostics`), per
    file. Every method must be called on the GUI thread. Added in API 1.3.0."""

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """The name it was made with."""

    @abc.abstractmethod
    def set(self, target: View | Path | str, items: Sequence[Diagnostic]) -> None:
        """Show ``items`` for ``target`` — replacing what this collection showed there
        before (``[]`` clears it).

        * ``target``: a :class:`View` (an untitled tab too), or the absolute path of a file
          (``Path`` or ``str``), open or not: a file opened later shows them then.
        * Regions are character offsets into the target's text as it is now: the view's
          text, the open tab's text for a path that is open, else the file on disk (read in
          the background — the squiggles appear a moment later). Offsets past the end are
          clamped. Afterwards the squiggles follow the user's edits until you set them
          again.
        * A bad item raises ``TypeError`` / ``ValueError`` and nothing changes; a relative
          path raises ``ValueError``, a closed view ``RuntimeError``.
        """

    @abc.abstractmethod
    def clear(self, target: View | Path | str | None = None) -> None:
        """Remove this collection's diagnostics of ``target`` (None: of every file)."""

    @abc.abstractmethod
    def dispose(self) -> None:
        """Remove all of them and retire the collection (it is disposed anyway when the
        plugin stops); calling it again does nothing. A disposed collection ignores
        :meth:`set` and :meth:`clear`."""
