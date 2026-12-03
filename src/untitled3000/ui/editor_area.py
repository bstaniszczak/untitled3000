"""The editor areas of a window: the main window's and those of its floating windows.

An :class:`EditorArea` is one tab area (an ``EditorTabs`` with its groups) shown in a
top-level window, its *host*: the main window (``MainFrame``) or a floating window owned by
it. Every area belongs to one ``MainFrame`` (``area.frame``), which keeps the commands, the
panes and the language server / git / debugger / review bridges for all of them.

:class:`EditorAreas` (``MainFrame.areas``) lists them, main first. The **active area** is
the one focused last (``core/focus_order``): the active editor, the command context, the
context keys, the quick panel, dialogs and status messages follow it. The main area always
exists; its notebook is the shown workspace's (``MainFrame.notebook``, swapped when the
project changes).

A host knows its area as ``host.editor_area`` (set by :meth:`EditorAreas.add`; the main
window's property), so :func:`area_of` finds the area of any widget inside it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.focus_order import FocusOrder
from untitled3000.core.windows import MAIN
from untitled3000.ui.editor.page import EditorPage

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.status_bar import StatusBarController
    from untitled3000.ui.tabs import EditorTabs


class EditorArea:
    """One tab area shown in ``host``. ``notebook`` is the ``EditorTabs`` itself, or a
    callable returning the current one (the main area: the shown workspace's)."""

    def __init__(
        self,
        frame: MainFrame,
        host: wx.Frame,
        notebook: EditorTabs | Callable[[], EditorTabs],
        *,
        window_id: int = MAIN,
        status: StatusBarController | None = None,
    ) -> None:
        self.frame = frame
        self.host = host
        self._notebook = notebook
        self.window_id = window_id
        self._status = status

    def __repr__(self) -> str:
        return f"<EditorArea window={self.window_id}>"

    @property
    def floating(self) -> bool:
        return self.window_id != MAIN

    @property
    def notebook(self) -> EditorTabs:
        nb = self._notebook
        return nb() if callable(nb) else nb

    @property
    def status(self) -> StatusBarController:
        """The status bar of the host (the main window's when the host has none)."""
        return self._status if self._status is not None else self.frame.status_ctl

    @status.setter
    def status(self, controller: StatusBarController) -> None:
        """The host's own bar: ``StatusBarController(frame, area)`` needs the area first."""
        self._status = controller

    @property
    def alive(self) -> bool:
        return bool(self.host) and not self.host.IsBeingDeleted()

    def pages(self) -> list[EditorPage]:
        nb = self.notebook
        out = []
        for i in range(nb.GetPageCount()):
            page = nb.GetPage(i)
            if isinstance(page, EditorPage):
                out.append(page)
        return out

    def active_page(self) -> wx.Window | None:
        nb = self.notebook
        idx = nb.GetSelection()
        return nb.GetPage(idx) if idx >= 0 else None

    def active_view(self) -> EditorView | None:
        page = self.active_page()
        return page.view if isinstance(page, EditorPage) else None

    def holds(self, page: wx.Window | None) -> bool:
        return page is not None and self.notebook.GetPageIndex(page) >= 0


class EditorAreas:
    """The areas of one ``MainFrame``: the main one plus the floating ones (oldest first)."""

    def __init__(self, main: EditorArea) -> None:
        self.main = main
        self._floating: list[EditorArea] = []
        self._order = FocusOrder(main)

    # -- queries -------------------------------------------------------------------------
    def all(self) -> list[EditorArea]:
        """Main first, then the floating ones that are still there."""
        return [self.main, *(a for a in self._floating if a.alive)]

    def floating(self) -> list[EditorArea]:
        return [a for a in self._floating if a.alive]

    @property
    def active(self) -> EditorArea:
        """The area focused last that is still there (the main one at worst)."""
        return self._order.head(lambda a: a.alive)

    def of_page(self, page: wx.Window | None) -> EditorArea | None:
        """The area whose notebook holds ``page`` (None: no shown area, e.g. parked)."""
        if page is None:
            return None
        return next((a for a in self.all() if a.holds(page)), None)

    def of_view(self, view: EditorView) -> EditorArea | None:
        return self.of_page(view.page or view.GetParent())

    # -- changes -------------------------------------------------------------------------
    def add(self, area: EditorArea) -> None:
        """A floating area (not focused yet)."""
        if area is self.main or area in self._floating:
            return
        self._floating.append(area)
        self._order.add(area)
        area.host.editor_area = area  # type: ignore[attr-defined]  (see area_of)

    def remove(self, area: EditorArea) -> bool:
        """A floating area goes away. True when it was the active one (the most recently
        focused, also while its host is being deleted)."""
        if area in self._floating:
            self._floating.remove(area)
        return self._order.remove(area)

    def focus(self, area: EditorArea) -> bool:
        """``area`` got the focus. True when the active area changed."""
        if area is not self.main and area not in self._floating:
            return False
        before = self.active
        self._order.touch(area)
        return self.active is not before


def area_of(widget: Any) -> EditorArea | None:
    """The editor area of the top-level window ``widget`` is in (None: not an editor
    window, or no widget)."""
    if not widget:
        return None
    top = widget if isinstance(widget, wx.TopLevelWindow) else widget.GetTopLevelParent()
    area = getattr(top, "editor_area", None)
    return area if isinstance(area, EditorArea) else None
