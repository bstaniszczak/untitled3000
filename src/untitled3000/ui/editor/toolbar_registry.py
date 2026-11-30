"""Tab toolbars (Plugin API 1.2.0): which toolbars show above which tabs.

:class:`TabToolbars` (``app.tab_toolbars``) holds the registered toolbars (plugins'
``ctx.tab_toolbar``, ``ui/plugins/toolbars.py``) and every tab's toolbar controller
(``ui/editor/tab_toolbar.PageToolbars``): a toolbar that comes or goes reaches the open tabs
at once; :meth:`TabToolbars.context_changed` (a plugin set a context key) re-reads the
``when`` clauses of the bars on screen, coalesced to one pass per dispatcher turn. Values
set per tab are dropped when the tab's buffer closes.

No wx here; the widgets are in ``ui/editor/tab_toolbar.py``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from untitled3000.core.disposable import Disposable
from untitled3000.core.events import BufferClosed
from untitled3000.core.providers import Selector, selector_matches


class ToolbarEntry(Protocol):
    """A registered toolbar, as the tabs see it (``PluginTabToolbar``)."""

    key: str
    plugin: str
    seq: int
    selector: Selector

    @property
    def items(self) -> Sequence[Any]: ...

    @property
    def alive(self) -> bool: ...

    def forget(self, buffer_id: int) -> None: ...


class ToolbarController(Protocol):
    def sync(self) -> None: ...

    def entry_gone(self, entry: ToolbarEntry) -> None: ...

    def refresh(self) -> None: ...

    def alive(self) -> bool: ...


class TabToolbars:
    def __init__(self, app: Any = None) -> None:
        self.app = app
        self.entries: list[ToolbarEntry] = []
        self.controllers: list[ToolbarController] = []
        self._seq = 0
        self._closed: Disposable | None = None

    def add(self, entry: ToolbarEntry) -> Disposable:
        if any(e.key == entry.key for e in self.entries):
            raise ValueError(f"tab toolbar {entry.key!r} exists already")
        self._seq += 1
        entry.seq = self._seq
        self.entries.append(entry)
        bus = getattr(self.app, "bus", None)
        if self._closed is None and bus is not None:
            self._closed = bus.on(BufferClosed, self._on_closed)
        self._resync()

        def remove() -> None:
            if entry not in self.entries:
                return
            self.entries.remove(entry)
            for c in self._live():
                c.entry_gone(entry)

        return Disposable(remove)

    def matching(self, *, syntax: str, path: Path | None, root: Path | None) -> list[ToolbarEntry]:
        """The live toolbars for a tab, by plugin name then registration."""
        if not self.entries:
            return []
        p = str(path) if path is not None else None
        r = str(root) if root is not None else None
        found = [
            e
            for e in self.entries
            if e.alive
            and selector_matches(
                e.selector, syntax=syntax, path=p, root=r, case_sensitive=os.name != "nt"
            )
        ]
        return sorted(found, key=lambda e: (e.plugin, e.seq))

    def attach(self, controller: ToolbarController) -> Callable[[], None]:
        self.controllers.append(controller)

        def detach() -> None:
            if controller in self.controllers:
                self.controllers.remove(controller)

        return detach

    def _live(self) -> list[ToolbarController]:
        self.controllers = [c for c in self.controllers if c.alive()]
        return list(self.controllers)

    def _resync(self) -> None:
        for c in self._live():
            c.sync()

    def context_changed(self) -> None:
        """Context keys changed: the ``when`` clauses of the bars are read again (once per
        dispatcher turn)."""
        if not self.entries:
            return
        dispatcher = getattr(self.app, "dispatcher", None)
        if dispatcher is None:
            self._refresh_all()
        else:
            dispatcher.post_latest(("tab_toolbars", "context"), self._refresh_all)

    def _refresh_all(self) -> None:
        for c in self._live():
            c.refresh()

    def _on_closed(self, evt: BufferClosed) -> None:
        for e in list(self.entries):
            e.forget(evt.buffer_id)
