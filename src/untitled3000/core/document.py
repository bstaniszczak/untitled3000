"""DocumentOwner: the state of one open document that does not belong to a view. No wx.

Scintilla keeps a document (text, undo history, save point, markers, indicators, annotations,
fold levels, lexer state) apart from the views that show it (selections, scroll position,
which folds are closed, zoom, styles). An editor tab can therefore move to another window as
a **new** view on the same document instead of reparenting the widget. Everything we keep
next to the text must follow the document, not the widget: that is this object.

The owner holds:

* ``buffer`` - the :class:`~untitled3000.core.buffer.Buffer` (path, format, disk state);
* ``journal`` - the :class:`~untitled3000.core.undo_journal.UndoJournal` mirroring
  Scintilla's undo history (saved with hot-exit buffers);
* ``change_counter`` - increments on every text modification; save snapshots, the language
  servers' stamps and many caches compare it, so it must not restart with a new view;
* ``restored_dirty`` - the text came from a hot-exit buffer without a matching save point;
* ``journal_paused`` - modifications are not recorded (loading a file, replaying history);
* ``lsp_doc`` / ``git_doc`` - the language server and git state of the document (opaque
  here: ``ui.lsp.bridge.ViewDoc`` / ``ui.git.bridge.GitDoc``).

Views register with :meth:`attach` / :meth:`detach`. Scintilla sends every modification of a
document to **every** view that shows it, so only the *recording* view (:attr:`view`, the
first one attached) updates the journal and the change counter - otherwise two views would
record each edit twice. Today a document has exactly one view; during a move the new view is
attached before the old one is detached, so the old one keeps recording until it lets go.
See ``docs/dev/document-owner.md``.
"""

from __future__ import annotations

from typing import Any, Protocol, cast

from untitled3000.core.buffer import Buffer
from untitled3000.core.undo_journal import UndoJournal


class DocumentView(Protocol):
    """What the owner needs from a view (``ui.editor.view.EditorView``)."""

    def GetModify(self) -> bool: ...


class DocumentOwner[V: DocumentView]:
    """The per-buffer state shared by every view of one Scintilla document."""

    def __init__(self, buffer: Buffer) -> None:
        self.buffer = buffer
        self._views: list[V] = []
        # mirror of Scintilla's undo history, saved with hot-exit buffers (core/undo_journal)
        self.journal = UndoJournal(is_clean=self._is_clean)
        self.change_counter = 0  # increments on every text modification (save snapshots)
        self.restored_dirty = False  # hot-exit text without a save point (see EditorView.dirty)
        self.journal_paused = False  # loading / replaying: modifications are not recorded
        self.lsp_doc: Any = None  # ui.lsp.bridge.ViewDoc while a language server has it open
        self.git_doc: Any = None  # ui.git.bridge.GitDoc while the file is in a git repository

    def _is_clean(self) -> bool:
        view = self.view
        return view is None or not view.GetModify()

    # -- views ------------------------------------------------------------------------------
    @property
    def views(self) -> tuple[V, ...]:
        """The attached views, the recording one first."""
        return tuple(self._views)

    @property
    def view(self) -> V | None:
        """The view that records modifications (the first attached); None without views."""
        return self._views[0] if self._views else None

    def attach(self, view: V) -> None:
        """``view`` shows this document now (idempotent)."""
        if not any(v is view for v in self._views):
            self._views.append(view)

    def detach(self, view: V) -> None:
        """``view`` no longer shows this document; the next attached view records."""
        self._views = [v for v in self._views if v is not view]

    def records(self, view: object) -> bool:
        """``view`` is the one that records modifications (journal, change counter)."""
        return bool(self._views) and self._views[0] is view

    def modified(self) -> int:
        """One modification of the text happened: the new change counter."""
        self.change_counter += 1
        return self.change_counter


def live_view[T](view: T) -> T | None:
    """The view that shows ``view``'s document now: ``view`` itself, or the view its tab
    moved to (``ui/editor/move.py``); None once the tab was closed (a destroyed wx window
    is falsy). For callbacks that captured a view and arrive later (a timer, a result from
    a thread). An object without an ``owner`` stands for itself."""
    owner: DocumentOwner[Any] | None = getattr(view, "owner", None)
    current = owner.view if owner is not None else view
    return cast("T", current) if current else None
