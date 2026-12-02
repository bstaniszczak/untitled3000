"""The editor tabs: tab groups (splits) with our own owner-drawn tab bar.

Why not ``wx.aui.AuiNotebook``: its tab text colour can't be themed from wxPython (a Python
``AuiTabArt.DrawTab`` override is never called; the stock arts pick the text colour themselves,
see docs/dev/editor-tabs.md), so the editor tabs could never look like
the Markdown Edit / Preview tabs (``ui/editor/page.py``) — which they now do, on every OS.

* :class:`EditorTabs` (``frame.notebook``, one per workspace) owns the tab *groups* of a split
  editor area, laid out from a ``core.tab_layout`` tree with sashes between them (dragged
  here). **Pages are its direct children and are never reparented**: moving a tab to another
  group only moves, shows and hides it (an editor with a WebView preview survives that).
  Its API is the subset of ``AuiNotebook`` the app used (``GetPageCount``, ``GetPage``,
  ``GetPageIndex``, ``GetSelection``, ``SetSelection``, ``AddPage``, ``InsertPage``,
  ``RemovePage``, ``DeletePage``, ``DeleteAllPages``, page text / tooltip, ``Split``,
  ``UnsplitAll``) plus group helpers; the **page index is the display order** (groups left →
  right / top → bottom, tabs left → right). Events are plain callbacks:
  ``on_page_changed()`` (the current page — the active group's selected tab — changed),
  ``on_page_close(page)`` (close button / middle click), ``on_tab_menu(page)`` (right click).
* :class:`TabBar` (``ui/tab_bar.py``, re-exported here) — one per group: draws the tabs,
  hit-tests, hover / close button, tooltips, overflow (scroll arrows + the list of the group's
  tabs) and starts tab drags; where a dragged tab lands (another place in a bar, another group,
  an edge = a new group) is decided by the container, which also shows the drop hint.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import wx

from untitled3000.core import tab_layout
from untitled3000.core.async_bridge import Dispatcher
from untitled3000.core.tab_layout import Node, Sash, Side
from untitled3000.ui.deferred import post_alive
from untitled3000.ui.fonts import ui_face
from untitled3000.ui.tab_bar import TabBar, TabColours

DIRECTIONS: dict[int, Side] = {
    wx.LEFT: "left",
    wx.RIGHT: "right",
    wx.TOP: "top",
    wx.BOTTOM: "bottom",
}

# metrics in DIP (scaled with FromDIP); the tab bar's own are in ui/tab_bar.py
SASH = 4
MIN_GROUP = 120


class _Tab:
    __slots__ = ("page", "text", "tooltip")

    def __init__(self, page: wx.Window, text: str) -> None:
        self.page = page
        self.text = text
        self.tooltip = ""


class _Group:
    def __init__(self, gid: int) -> None:
        self.gid = gid
        self.tabs: list[_Tab] = []
        self.selected: wx.Window | None = None
        self.page_rect = wx.Rect(0, 0, 0, 0)
        self.bar: TabBar

    def find(self, page: wx.Window) -> int:
        for i, t in enumerate(self.tabs):
            if t.page is page:
                return i
        return -1


@dataclass
class DropTarget:
    """Where a dragged tab goes: into group ``gid`` at ``index`` (``kind`` "bar"; ``area``:
    dropped on the group's page area, not on its bar), or a new group on ``side`` of it
    ("split")."""

    kind: Literal["bar", "split"]
    gid: int
    index: int = 0
    side: Side | None = None
    area: bool = False


class _DropHint(wx.Frame):
    """Translucent rectangle showing where a dragged tab lands (like AUI's hint)."""

    def __init__(self, parent: wx.Window, colour: wx.Colour) -> None:
        style = wx.FRAME_TOOL_WINDOW | wx.FRAME_FLOAT_ON_PARENT | wx.FRAME_NO_TASKBAR
        super().__init__(parent, style=style | wx.NO_BORDER)
        self.SetBackgroundColour(colour)
        if self.CanSetTransparent():
            self.SetTransparent(70)
        self.Enable(False)


class EditorTabs(wx.Panel):
    """The editor area of one workspace: tab groups + their bars (see the module doc)."""

    def __init__(self, parent: wx.Window, dispatcher: Dispatcher) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.TAB_TRAVERSAL)
        self._dispatcher = dispatcher
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.colours = TabColours.default()
        self.tab_font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))
        self.on_page_changed: Callable[[], None] | None = None
        self.on_page_close: Callable[[wx.Window], None] | None = None
        self.on_tab_menu: Callable[[wx.Window], None] | None = None
        self.drop_target_factory: Callable[[], wx.DropTarget] | None = None
        self._groups: dict[int, _Group] = {}
        self._next_gid = 0
        self._mru: list[int] = []  # group ids, most recently active last
        self._flat: list[tuple[_Group, _Tab]] | None = None
        self._pos: dict[int, int] = {}  # id(page) → index (with _flat)
        self._current: wx.Window | None = None
        self._sashes: list[Sash] = []
        self._rects: dict[int, tab_layout.Rect] = {}  # gid -> its rectangle (last layout)
        self._sash_drag: tuple[Sash, wx.Point] | None = None
        self._hint: _DropHint | None = None
        self.drop: DropTarget | None = None  # while a tab is dragged
        #: routes tab drags over every tab area of the window (``ui/tab_drag.TabDrag``)
        self.drag_router: Any = None
        self._bar_h = 0
        first = self._new_group()
        self._root: Node = first.gid
        self._active = first.gid
        self._mru.append(first.gid)
        self.Bind(wx.EVT_SIZE, lambda e: self._relayout())
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_CHILD_FOCUS, self._on_child_focus)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        self.Bind(wx.EVT_LEFT_UP, self._on_left_up)
        self.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, lambda e: self._end_sash_drag())
        self.Bind(wx.EVT_DPI_CHANGED, self._on_dpi_changed)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

    # == AuiNotebook-compatible API ============================================================
    def GetPageCount(self) -> int:
        return len(self._order())

    def GetPage(self, index: int) -> wx.Window:
        order = self._order()
        if not 0 <= index < len(order):
            raise IndexError(f"no tab {index}")
        return order[index][1].page

    def GetPageIndex(self, page: wx.Window | None) -> int:
        order = self._order()
        i = self._pos.get(id(page), -1)
        return i if i >= 0 and order[i][1].page is page else -1

    def GetCurrentPage(self) -> wx.Window | None:
        g = self._groups.get(self._active)
        return g.selected if g is not None else None

    def GetSelection(self) -> int:
        page = self.GetCurrentPage()
        return self.GetPageIndex(page) if page is not None else -1

    def SetSelection(self, index: int) -> int:
        old = self.GetSelection()
        if 0 <= index < self.GetPageCount():
            self.select_page(self.GetPage(index))
        return old

    def AddPage(
        self, page: wx.Window, text: str, select: bool = False, *, group: int | None = None
    ) -> bool:
        """Append to the active group (or the group with id ``group``)."""
        g = self._groups.get(group if group is not None else self._active) or self._active_g()
        return self._insert(g, len(g.tabs), page, text, select)

    def InsertPage(self, index: int, page: wx.Window, text: str, select: bool = False) -> bool:
        """Insert before the tab now at ``index``, in that tab's group."""
        order = self._order()
        if 0 <= index < len(order):
            g, tab = order[index]
            return self._insert(g, g.tabs.index(tab), page, text, select)
        g = order[-1][0] if order else self._active_g()
        return self._insert(g, len(g.tabs), page, text, select)

    def RemovePage(self, index: int) -> bool:
        """Take the tab out without destroying its page (hidden)."""
        order = self._order()
        if not 0 <= index < len(order):
            return False
        g, tab = order[index]
        refocus = self._focus_inside()
        self._detach(g, tab)
        tab.page.Hide()
        self._after_change(refocus)
        return True

    def DeletePage(self, index: int) -> bool:
        if not 0 <= index < self.GetPageCount():
            return False
        page = self.GetPage(index)
        self.RemovePage(index)
        page.Destroy()
        return True

    def DeleteAllPages(self) -> bool:
        pages = [t.page for _g, t in self._order()]
        keep = self._groups[tab_layout.leaves(self._root)[0]]
        for g in list(self._groups.values()):
            g.tabs.clear()
            g.selected = None
            if g is not keep:
                self._forget_group(g)
        self._root = keep.gid
        self._active = keep.gid
        self._mru = [keep.gid]
        self._flat = None
        for p in pages:
            p.Destroy()
        keep.bar.invalidate()
        self._relayout()
        self._notify()
        return True

    def GetPageText(self, index: int) -> str:
        return self._order()[index][1].text

    def SetPageText(self, index: int, text: str) -> bool:
        g, tab = self._order()[index]
        if tab.text != text:
            tab.text = text
            g.bar.invalidate(reveal=tab.page is g.selected)
        return True

    def GetPageToolTip(self, index: int) -> str:
        return self._order()[index][1].tooltip

    def SetPageToolTip(self, index: int, tip: str) -> bool:
        self._order()[index][1].tooltip = tip
        return True

    def Split(self, index: int, direction: int) -> None:
        """AuiNotebook-style: the tab at ``index`` goes to a new group on ``direction``
        (``wx.LEFT`` / ``RIGHT`` / ``TOP`` / ``BOTTOM``) of its group."""
        side = DIRECTIONS.get(direction)
        if side is not None and 0 <= index < self.GetPageCount():
            self.split_page(self.GetPage(index), side)

    def UnsplitAll(self) -> None:
        """Every tab back into one group (the first), the current tab stays current."""
        ids = tab_layout.leaves(self._root)
        if len(ids) < 2:
            return
        current = self.GetCurrentPage()
        refocus = self._focus_inside()
        keep = self._groups[ids[0]]
        self.Freeze()
        try:
            for gid in ids[1:]:
                g = self._groups[gid]
                keep.tabs.extend(g.tabs)
                self._forget_group(g)
            self._root = keep.gid
            self._mru = [keep.gid]
            self._active = keep.gid
            self._flat = None
            for t in keep.tabs:
                if t.page is not current and t.page is not keep.selected:
                    t.page.Hide()
            if current is not None:
                self._select_in_group(keep, current)
            keep.bar.invalidate(reveal=True)
            self._relayout()
        finally:
            self.Thaw()
        self._after_change(refocus)

    # == groups ================================================================================
    def group_count(self) -> int:
        return len(self._groups)

    def groups(self) -> list[list[wx.Window]]:
        """Pages of every group (display order)."""
        return [[t.page for t in self._groups[gid].tabs] for gid in tab_layout.leaves(self._root)]

    def group_ids(self) -> list[int]:
        return tab_layout.leaves(self._root)

    def group_selection(self, gid: int) -> wx.Window | None:
        return self._groups[gid].selected

    def active_group(self) -> int:
        return self._active

    def is_active_group(self, gid: int) -> bool:
        return gid == self._active

    def group_of(self, page: wx.Window) -> int | None:
        found = self._find(page)
        return found[0].gid if found is not None else None

    def group_pages(self, page: wx.Window) -> list[wx.Window]:
        """Pages of ``page``'s group in display order ([] if it isn't a tab here)."""
        found = self._find(page)
        return [t.page for t in found[0].tabs] if found is not None else []

    def same_group(self, a: wx.Window, b: wx.Window) -> bool:
        ga, gb = self.group_of(a), self.group_of(b)
        return ga is not None and ga == gb

    def visible_pages(self) -> list[wx.Window]:
        """The selected page of every group (shown on screen), display order."""
        out = []
        for gid in tab_layout.leaves(self._root):
            sel = self._groups[gid].selected
            if sel is not None:
                out.append(sel)
        return out

    def bar(self, gid: int) -> TabBar:
        return self._groups[gid].bar

    def group_rect(self, gid: int) -> tab_layout.Rect:
        """Group ``gid``'s rectangle (its tab bar and page) in this panel's client
        coordinates, as last laid out (``(0, 0, 0, 0)`` before the first layout)."""
        return self._rects.get(gid, (0, 0, 0, 0))

    def recent_groups(self) -> list[int]:
        """Group ids in the order they were active, the active one last."""
        return [gid for gid in self._mru if gid in self._groups]

    def bar_of(self, page: wx.Window) -> TabBar | None:
        found = self._find(page)
        return found[0].bar if found is not None else None

    def select_page(self, page: wx.Window, *, focus: bool = False) -> None:
        """Make ``page`` the current tab (selected in its group, its group active)."""
        found = self._find(page)
        if found is None:
            return
        g, _tab = found
        unchanged = g.selected is page and g.gid == self._active
        refocus = focus or (self._focus_inside() and not unchanged)
        self._select_in_group(g, page)
        self._activate(g)
        self._after_change(refocus)

    def select_in_group(self, page: wx.Window) -> None:
        """Show ``page`` in its group without making that group the active one."""
        found = self._find(page)
        if found is not None:
            refocus = self._focus_inside() and found[0].gid == self._active
            self._select_in_group(found[0], page)
            self._after_change(refocus)

    def move_page(self, page: wx.Window, gid: int, index: int) -> None:
        """Move a tab to position ``index`` of group ``gid`` (the same group: reorder)."""
        found = self._find(page)
        dest = self._groups.get(gid)
        if found is None or dest is None:
            return
        src, tab = found
        refocus = self._focus_inside()
        if src is dest:
            pos = src.tabs.index(tab)
            index = max(0, min(index, len(src.tabs)))
            if index > pos:
                index -= 1
            if index != pos:
                src.tabs.remove(tab)
                src.tabs.insert(index, tab)
                self._flat = None
            self._select_in_group(src, page)
            self._activate(src)
            src.bar.invalidate(reveal=True)
            self._after_change(refocus)
            return
        self.Freeze()
        try:
            self._detach(src, tab)
            dest.tabs.insert(max(0, min(index, len(dest.tabs))), tab)
            self._flat = None
            self._select_in_group(dest, page)
            self._activate(dest)
            dest.bar.invalidate(reveal=True)
            self._relayout()
        finally:
            self.Thaw()
        self._after_change(refocus)

    def split_page(self, page: wx.Window, side: Side, target: int | None = None) -> bool:
        """Move ``page`` to a new group on ``side`` of group ``target`` (default: its own;
        refused when that would leave its own group empty)."""
        found = self._find(page)
        if found is None:
            return False
        src = found[0]
        dest = self._groups.get(target if target is not None else src.gid)
        if dest is None or (dest is src and len(src.tabs) < 2):
            return False
        g = self._new_group()
        self._root = tab_layout.insert_beside(self._root, dest.gid, g.gid, side)
        self.move_page(page, g.gid, 0)
        return True

    def add_group(self, side: Side, beside: int | None = None) -> int:
        """A new, empty group on ``side`` of group ``beside`` (default: the active one); its
        id. A tab arriving from another window goes there (``ui/tab_transfer.py``); an
        empty group is dropped again by :meth:`prune_empty_groups`."""
        dest = self._groups.get(beside if beside is not None else self._active)
        if dest is None:
            dest = self._active_g()
        g = self._new_group()
        self._root = tab_layout.insert_beside(self._root, dest.gid, g.gid, side)
        self._flat = None
        self._relayout()
        return g.gid

    def move_to_side(self, page: wx.Window, side: Side) -> bool:
        """*Move Tab to Right / Bottom Group*: into the neighbouring group on ``side``, or
        a new one there (refused for the only tab of a group without such a neighbour)."""
        found = self._find(page)
        if found is None:
            return False
        nb = tab_layout.neighbour(self._root, found[0].gid, side)
        if nb is not None:
            self.move_page(page, nb, len(self._groups[nb].tabs))
            return True
        return self.split_page(page, side)

    # -- session ------------------------------------------------------------------------------
    def layout_snapshot(self, keep: list[int]) -> tuple[Any, tab_layout.Orientation, list[float]]:
        """The layout of the groups ``keep`` (group ids, in the order they are saved): the
        tree (``core.tab_layout.to_json``, None for one group) and the root's orientation +
        ratios (the session's ``LayoutState``)."""
        node = tab_layout.restrict(self._root, keep)
        if node is None or isinstance(node, int):
            return None, "horizontal", []
        index = {gid: i for i, gid in enumerate(keep)}
        return tab_layout.to_json(node, index), node.orientation, list(node.ratios)

    def prepare_groups(
        self, count: int, tree: Any, orientation: str, ratios: list[float]
    ) -> list[int]:
        """An empty editor area → ``count`` empty groups arranged as saved; their ids in the
        saved order (pages then go in with ``AddPage(..., group=id)``; call
        :meth:`prune_empty_groups` after)."""
        if self.GetPageCount() or len(self._groups) > 1 or count <= 1:
            return [self._active] * max(count, 1)
        node = tab_layout.from_json(tree, count) if tree is not None else None
        if node is None:
            orient = "vertical" if orientation == "vertical" else "horizontal"
            node = tab_layout.flat(orient, ratios, count)
        gids = [self._active] + [self._new_group().gid for _ in range(count - 1)]
        self._root = tab_layout.relabel(node, gids)
        self._flat = None
        self._relayout()
        return gids

    def prune_empty_groups(self) -> None:
        for g in [g for g in self._groups.values() if not g.tabs]:
            if len(self._groups) > 1:
                self._drop_group(g)
        self._relayout()

    # == theme =================================================================================
    def apply_theme(self, theme: Any) -> None:
        self.colours = TabColours.from_theme(theme)
        self.SetBackgroundColour(self.colours.sash)
        if self._hint:
            self._hint.SetBackgroundColour(self.colours.accent)
        for g in self._groups.values():
            g.bar.Refresh()
        self.Refresh()

    # == internals =============================================================================
    def _order(self) -> list[tuple[_Group, _Tab]]:
        if self._flat is None:
            flat: list[tuple[_Group, _Tab]] = []
            for gid in tab_layout.leaves(self._root):
                g = self._groups[gid]
                flat.extend((g, t) for t in g.tabs)
            self._flat = flat
            self._pos = {id(t.page): i for i, (_g, t) in enumerate(flat)}
        return self._flat

    def _find(self, page: wx.Window | None) -> tuple[_Group, _Tab] | None:
        i = self.GetPageIndex(page)
        return self._order()[i] if i >= 0 else None

    def _active_g(self) -> _Group:
        g = self._groups.get(self._active)
        if g is None:
            g = self._groups[tab_layout.leaves(self._root)[0]]
            self._active = g.gid
        return g

    def _new_group(self) -> _Group:
        g = _Group(self._next_gid)
        self._next_gid += 1
        g.bar = TabBar(self, g)
        if self.drop_target_factory is not None:
            g.bar.SetDropTarget(self.drop_target_factory())
        self._groups[g.gid] = g
        return g

    def set_drop_target_factory(self, factory: Callable[[], wx.DropTarget]) -> None:
        """Files dropped on the editor area or a tab bar (``factory()`` per window)."""
        self.drop_target_factory = factory
        self.SetDropTarget(factory())
        for g in self._groups.values():
            g.bar.SetDropTarget(factory())

    def _forget_group(self, g: _Group) -> None:
        self._groups.pop(g.gid, None)
        if g.gid in self._mru:
            self._mru.remove(g.gid)
        bar = g.bar
        bar.Hide()
        # the bar may be handling the mouse event that emptied its group (drag, close)
        post_alive(self._dispatcher, bar, bar.Destroy)

    def _drop_group(self, g: _Group) -> None:
        """Remove an empty group from the layout (never the last one)."""
        root = tab_layout.remove(self._root, g.gid)
        if root is None:
            return
        self._root = root
        self._forget_group(g)
        self._flat = None
        if self._active == g.gid:
            g2 = self._groups[self._mru[-1]] if self._mru else self._active_g()
            self._activate(g2)
        self._relayout()

    def _insert(self, g: _Group, pos: int, page: wx.Window, text: str, select: bool) -> bool:
        if page.GetParent() is not self:
            page.Reparent(self)
        refocus = self._focus_inside()
        g.tabs.insert(max(0, min(pos, len(g.tabs))), _Tab(page, text))
        self._flat = None
        if select or g.selected is None:
            self._select_in_group(g, page)
        else:
            page.Hide()
        if select:
            self._activate(g)
        g.bar.invalidate(reveal=select)
        self._after_change(refocus and select)
        return True

    def _detach(self, g: _Group, tab: _Tab) -> None:
        """Take ``tab`` out of ``g``; the group selects a neighbour or disappears."""
        pos = g.tabs.index(tab)
        g.tabs.remove(tab)
        self._flat = None
        if g.selected is tab.page:
            g.selected = None
            if g.tabs:
                self._select_in_group(g, g.tabs[min(pos, len(g.tabs) - 1)].page)
        g.bar.invalidate(reveal=True)
        if not g.tabs and len(self._groups) > 1:
            self._drop_group(g)

    def _select_in_group(self, g: _Group, page: wx.Window) -> None:
        old = g.selected
        if old is page:
            return
        g.selected = page
        if g.page_rect.width > 0 and page.GetRect() != g.page_rect:
            page.SetSize(g.page_rect)
        page.Show()
        if old is not None and old and g.find(old) >= 0:
            old.Hide()
        g.bar.invalidate(reveal=True)

    def _activate(self, g: _Group) -> None:
        if g.gid in self._mru:
            self._mru.remove(g.gid)
        self._mru.append(g.gid)
        if self._active == g.gid:
            return
        old = self._groups.get(self._active)
        self._active = g.gid
        if old is not None:
            old.bar.Refresh()  # the accent line moves to the active group
        g.bar.Refresh()

    def _focus_inside(self) -> bool:
        w = wx.Window.FindFocus()
        while w is not None:
            if w is self:
                return True
            if w.IsTopLevel():
                return False
            w = w.GetParent()
        return False

    def _after_change(self, refocus: bool) -> None:
        current = self.GetCurrentPage()
        if refocus and current is not None and current:
            focus_page(current)
        self._notify()

    def _notify(self) -> None:
        current = self.GetCurrentPage()
        if current is self._current:
            return
        self._current = current
        if self.on_page_changed is not None:
            self.on_page_changed()

    def request_close(self, page: wx.Window) -> None:
        """Close button / middle click on a tab."""
        if self.on_page_close is not None:
            self.on_page_close(page)
        else:
            post_alive(self._dispatcher, self, self._delete_page, page)

    def _delete_page(self, page: wx.Window) -> None:
        idx = self.GetPageIndex(page) if self else -1
        if idx >= 0:
            self.DeletePage(idx)

    def request_menu(self, page: wx.Window) -> None:
        if self.GetPageIndex(page) >= 0 and self.on_tab_menu is not None:
            self.on_tab_menu(page)

    # -- layout ---------------------------------------------------------------------------------
    def bar_height(self) -> int:
        if not self._bar_h:
            self._bar_h = self._active_g().bar.bar_height()
        return self._bar_h

    def _relayout(self) -> None:
        w, h = self.GetClientSize()
        rects, self._sashes = tab_layout.compute(self._root, (0, 0, w, h), self.FromDIP(SASH))
        self._rects = rects
        bh = self.bar_height()
        for gid, (x, y, gw, gh) in rects.items():
            g = self._groups[gid]
            bar_rect = wx.Rect(x, y, gw, min(bh, gh))
            if g.bar.GetRect() != bar_rect:
                g.bar.SetSize(bar_rect)
            if not g.bar.IsShown():
                g.bar.Show()
            g.page_rect = wx.Rect(x, y + bar_rect.height, gw, max(0, gh - bar_rect.height))
            page = g.selected
            if page is not None and page.GetRect() != g.page_rect:
                page.SetSize(g.page_rect)
        self.Refresh(eraseBackground=False)

    def _on_paint(self, _evt: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(self.colours.sash))
        dc.Clear()

    def _on_dpi_changed(self, evt: wx.DPIChangedEvent) -> None:
        evt.Skip()
        self._bar_h = 0
        for g in self._groups.values():
            g.bar.forget_metrics()
        post_alive(self._dispatcher, self, self._relayout)

    def _on_destroy(self, evt: wx.WindowDestroyEvent) -> None:
        evt.Skip()
        if evt.GetEventObject() is self and self._hint:
            self._hint.Destroy()
            self._hint = None

    def _on_child_focus(self, evt: wx.ChildFocusEvent) -> None:
        """Focus moved into a page (e.g. a click into another group's editor): that page
        becomes the current tab, as with AuiNotebook."""
        evt.Skip()
        w = evt.GetWindow()
        while w is not None and w.GetParent() is not self:
            if w.IsTopLevel():
                return
            w = w.GetParent()
        if w is None or isinstance(w, TabBar):
            return
        found = self._find(w)
        if found is None:
            return
        g = found[0]
        if g.selected is not w or g.gid != self._active:
            self._select_in_group(g, w)
            self._activate(g)
            self._notify()

    # -- sashes -----------------------------------------------------------------------------
    def _sash_at(self, pt: wx.Point) -> Sash | None:
        for s in self._sashes:
            x, y, w, h = s.rect
            if wx.Rect(x - 1, y - 1, w + 2, h + 2).Contains(pt):
                return s
        return None

    def _on_motion(self, evt: wx.MouseEvent) -> None:
        pt = evt.GetPosition()
        if self._sash_drag is not None:
            s, last = self._sash_drag
            horizontal = s.split.orientation == "horizontal"
            delta = pt.x - last.x if horizontal else pt.y - last.y
            if delta:
                tab_layout.drag_sash(s, delta, self.FromDIP(MIN_GROUP))
                self._sash_drag = (s, wx.Point(pt.x, pt.y))
                self._relayout()
            return
        s = self._sash_at(pt)
        if s is None:
            self.SetCursor(wx.NullCursor)
        else:
            horizontal = s.split.orientation == "horizontal"
            self.SetCursor(wx.Cursor(wx.CURSOR_SIZEWE if horizontal else wx.CURSOR_SIZENS))

    def _on_left_down(self, evt: wx.MouseEvent) -> None:
        s = self._sash_at(evt.GetPosition())
        if s is not None:
            pos = evt.GetPosition()
            self._sash_drag = (s, wx.Point(pos.x, pos.y))
            if not self.HasCapture():
                self.CaptureMouse()

    def _on_left_up(self, _evt: wx.MouseEvent) -> None:
        if self.HasCapture():
            self.ReleaseMouse()
        self._end_sash_drag()

    def _end_sash_drag(self) -> None:
        self._sash_drag = None

    def _on_leave(self, _evt: wx.MouseEvent) -> None:
        if self._sash_drag is None:
            self.SetCursor(wx.NullCursor)

    def sashes(self) -> list[Sash]:
        return list(self._sashes)

    def drag_sash(self, s: Sash, delta: int) -> None:
        tab_layout.drag_sash(s, delta, self.FromDIP(MIN_GROUP))
        self._relayout()

    # -- dragging tabs --------------------------------------------------------------------------
    def drop_target(self, page: wx.Window, screen_pt: wx.Point) -> DropTarget | None:
        """Where ``page`` would land if dropped at ``screen_pt`` (None: nowhere). ``page``
        may be a tab of another window's tab area (a drag between windows)."""
        found = self._find(page)
        src = found[0] if found is not None else None
        pt = self.ScreenToClient(screen_pt)
        for gid in tab_layout.leaves(self._root):
            g = self._groups[gid]
            br = g.bar.GetRect()
            if br.Contains(pt):
                return DropTarget("bar", gid, g.bar.insert_index_at(pt.x - br.x))
            pr = g.page_rect
            if pr.Contains(pt):
                side = tab_layout.drop_zone(pr.width, pr.height, pt.x - pr.x, pt.y - pr.y)
                if side is None:
                    if g is src:
                        return None
                    return DropTarget("bar", gid, len(g.tabs), area=True)
                if g is src and len(g.tabs) < 2:
                    return None
                return DropTarget("split", gid, side=side)
        return None

    # a dragged tab reports to ``drag_router`` when set (the window: the tab may be dropped
    # on another window's tab area or outside every window, ``ui/tab_drag.py``); without
    # one it can only move inside this tab area
    def drag_motion(self, page: wx.Window, screen_pt: wx.Point) -> None:
        if self.drag_router is not None:
            self.drag_router.motion(self, page, screen_pt)
        else:
            self.show_drop(self.drop_target(page, screen_pt))

    def drag_drop(self, page: wx.Window, screen_pt: wx.Point) -> None:
        if self.drag_router is not None:
            self.drag_router.drop(self, page, screen_pt)
        else:
            self.local_drop(page, screen_pt)

    def drag_cancel(self) -> None:
        if self.drag_router is not None:
            self.drag_router.cancel(self)
        else:
            self.show_drop(None)

    def local_drop(self, page: wx.Window, screen_pt: wx.Point) -> None:
        """A tab of this area dropped at ``screen_pt``: moved inside this area (or not)."""
        target = self.drop_target(page, screen_pt)
        self.show_drop(None)
        if target is not None:
            self.apply_drop(page, target)

    def apply_drop(self, page: wx.Window, target: DropTarget) -> None:
        if target.kind == "split" and target.side is not None:
            self.split_page(page, target.side, target.gid)
        else:
            self.move_page(page, target.gid, target.index)
        self.select_page(page, focus=True)

    def show_drop(self, target: DropTarget | None) -> None:
        """Show where a dragged tab would land (insertion marker / hint), or nothing."""
        self.drop = target
        for g in self._groups.values():
            want = None
            if target is not None and target.kind == "bar" and target.gid == g.gid:
                want = target.index
            if g.bar.drop_index != want:
                g.bar.drop_index = want
                g.bar.Refresh()
        hint_rect = None
        if target is not None and (target.kind == "split" or target.area):
            g = self._groups[target.gid]
            pr = g.page_rect
            x, y, w, h = tab_layout.side_rect((pr.x, pr.y, pr.width, pr.height), target.side)
            origin = self.ClientToScreen(wx.Point(x, y))
            hint_rect = wx.Rect(origin.x, origin.y, w, h)
        if hint_rect is None:
            if self._hint and self._hint.IsShown():
                self._hint.Hide()
            return
        if not self._hint:
            self._hint = _DropHint(wx.GetTopLevelParent(self), self.colours.accent)
        self._hint.SetSize(hint_rect)
        if not self._hint.IsShown():
            self._hint.ShowWithoutActivating()


def focus_page(page: wx.Window) -> None:
    """Keyboard focus into a tab's page: its editor if it has one."""
    view = getattr(page, "view", None)
    if view is not None and view and view.IsShown():
        view.SetFocus()
    else:
        page.SetFocus()
