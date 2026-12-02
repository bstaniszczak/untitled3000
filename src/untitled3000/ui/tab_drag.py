"""Dragging a tab between windows: where a dragged tab would land among all editor areas.

Every tab area of a ``MainFrame`` (the main window's and its floating windows') routes its
tab drags here (``EditorTabs.drag_router``). The tab bar keeps the mouse captured during a
drag, so it reports every position, also outside its own window:

* over **its own** tab area: as before (reorder, another group, a new group at an edge);
* over **another window's** tab area (the top-most window under the mouse): that area shows
  the drop marker / hint and the tab moves there on drop (``ui/tab_transfer.py``);
* **outside every window** of the editor: a new floating window opens where the tab was
  dropped, with the tab in it. The only tab of a floating window dragged out of it moves
  the window instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import wx

if TYPE_CHECKING:
    from untitled3000.ui.editor_area import EditorArea
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.tabs import EditorTabs

#: where a new window opens relative to the drop point (DIP): its title bar under the mouse
GRAB = (60, 12)


def _shown(area: EditorArea) -> bool:
    host = area.host
    return bool(host) and host.IsShown() and not host.IsIconized()


class TabDrag:
    """The drag router of ``frame``'s tab areas (``frame.tab_drag``)."""

    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self._marked: EditorTabs | None = None  # the area showing the drop marker

    # -- where ---------------------------------------------------------------------------
    def area_at(self, screen_pt: wx.Point) -> EditorTabs | None:
        """The tab area under ``screen_pt``: of the top-most of our windows there."""
        hits = [
            a
            for a in self.frame.areas.all()
            if _shown(a)
            and a.notebook.IsShownOnScreen()
            and a.notebook.GetScreenRect().Contains(screen_pt)
        ]
        if not hits:
            return None
        if len(hits) > 1:  # windows overlap: the one the mouse is over (top-most)
            win = wx.FindWindowAtPoint(screen_pt)
            top = win.GetTopLevelParent() if win else None
            for a in hits:
                if a.host is top:
                    return a.notebook
        return hits[0].notebook

    def outside(self, screen_pt: wx.Point) -> bool:
        """``screen_pt`` is over none of the editor's windows (main or floating)."""
        return not any(
            _shown(a) and a.host.GetScreenRect().Contains(screen_pt) for a in self.frame.areas.all()
        )

    # -- the drag ------------------------------------------------------------------------
    def _mark(self, nb: EditorTabs | None, page: wx.Window, screen_pt: wx.Point) -> None:
        if self._marked is not None and self._marked is not nb and self._marked:
            self._marked.show_drop(None)
        self._marked = nb
        if nb is not None:
            nb.show_drop(nb.drop_target(page, screen_pt))

    def motion(self, src: EditorTabs, page: wx.Window, screen_pt: wx.Point) -> None:
        from untitled3000.ui.tab_transfer import movable

        nb = self.area_at(screen_pt)
        if nb is not None and nb is not src and not movable(page):
            nb = None  # this tab cannot leave its window
        self._mark(nb, page, screen_pt)

    def drop(self, src: EditorTabs, page: wx.Window, screen_pt: wx.Point) -> None:
        from untitled3000.ui import tab_transfer

        nb = self.area_at(screen_pt)
        self._mark(None, page, screen_pt)
        if nb is src:
            src.local_drop(page, screen_pt)
            return
        frame = self.frame
        if nb is not None:
            target = nb.drop_target(page, screen_pt)
            if target is None or not tab_transfer.movable(page):
                return
            if target.kind == "split":
                tab_transfer.move(frame, page, nb, group=target.gid, side=target.side)
            else:
                index = None if target.area else target.index
                tab_transfer.move(frame, page, nb, group=target.gid, index=index)
            return
        if self.outside(screen_pt):
            self.to_new_window(page, screen_pt)

    def cancel(self, src: EditorTabs) -> None:
        if self._marked is not None and self._marked:
            self._marked.show_drop(None)
        self._marked = None
        if src:
            src.show_drop(None)

    def to_new_window(self, page: wx.Window, screen_pt: wx.Point) -> None:
        """``page`` dropped outside every window: a new floating window there (the only
        tab of a floating window: that window moves there)."""
        from untitled3000.ui import tab_transfer
        from untitled3000.ui.floating_window import default_rect, place

        frame = self.frame
        area = frame.areas.of_page(page)
        if area is None or not tab_transfer.movable(page):
            return
        host = area.host
        grab = host.FromDIP(wx.Size(*GRAB))
        dx, dy = grab.width, grab.height
        if area.floating and area.notebook.GetPageCount() == 1:
            size = host.GetSize()
            x, y, _w, _h = place((screen_pt.x - dx, screen_pt.y - dy, size.width, size.height))
            host.Move(wx.Point(x, y))
            return
        if not frame.can_create_floating_window():
            frame.set_status_message("No more floating windows can be opened")
            return
        _x, _y, w, h = default_rect(host)
        rect = (screen_pt.x - dx, screen_pt.y - dy, w, h)

        def go(real: wx.Window) -> None:
            if frame.areas.of_page(real) is None or not frame.can_create_floating_window():
                return
            win = frame.create_floating_window(rect=rect)
            tab_transfer.transfer(frame, real, win.notebook)

        tab_transfer.when_real(frame, page, go)
