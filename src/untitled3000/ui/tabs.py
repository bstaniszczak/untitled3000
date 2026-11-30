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
  ``on_page_close(page)`` (close button / middle click), ``on_tab_menu(index)`` (right click).
* :class:`TabBar` — one per group: draws the tabs, hit-tests, hover / close button, tooltips,
  overflow (scroll arrows + the list of the group's tabs) and starts tab drags; where a
  dragged tab lands (another place in a bar, another group, an edge = a new group) is decided
  by the container, which also shows the drop hint.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

import wx

from untitled3000.core import tab_layout
from untitled3000.core.tab_layout import Node, Sash, Side
from untitled3000.ui.fonts import ui_face

DIRECTIONS: dict[int, Side] = {
    wx.LEFT: "left",
    wx.RIGHT: "right",
    wx.TOP: "top",
    wx.BOTTOM: "bottom",
}

# metrics in DIP (scaled with FromDIP)
PAD_L = 12  # text starts here
GAP = 6  # text → close button
CLOSE = 16  # close button box
PAD_R = 6
MAX_TEXT = 240  # longer titles are ellipsized
TAB_GAP = 2
MARGIN_L = 4
TOP_GAP = 4  # the tabs sit on the editor: a small gap above them
BUTTON = 18  # scroll arrows / tab list button
SASH = 4
MIN_GROUP = 120


def _mix(a: wx.Colour, b: wx.Colour, t: float) -> wx.Colour:
    return wx.Colour(
        round(a.Red() + (b.Red() - a.Red()) * t),
        round(a.Green() + (b.Green() - a.Green()) * t),
        round(a.Blue() + (b.Blue() - a.Blue()) * t),
    )


@dataclass
class TabColours:
    """The Markdown Edit / Preview tab colours (``page._Tabs.apply_theme``)."""

    bar: wx.Colour
    active: wx.Colour  # the editor's background: the active tab continues the editor
    fg: wx.Colour
    active_fg: wx.Colour
    accent: wx.Colour
    line: wx.Colour
    sash: wx.Colour

    @property
    def hover(self) -> wx.Colour:
        return _mix(self.bar, self.active_fg, 0.07)

    @property
    def close_hover(self) -> wx.Colour:
        return _mix(self.bar, self.active_fg, 0.2)

    @classmethod
    def default(cls) -> TabColours:
        return cls(
            bar=wx.Colour("#2b2d30"),
            active=wx.Colour("#1e1f22"),
            fg=wx.Colour("#9da0a8"),
            active_fg=wx.Colour("#e8e8e8"),
            accent=wx.Colour("#4fa6ff"),
            line=wx.Colour("#3c3f45"),
            sash=wx.Colour("#2b2d30"),
        )

    @classmethod
    def from_theme(cls, theme: Any) -> TabColours:
        from untitled3000.ui.editor.styling import colour

        get = theme.color
        return cls(
            bar=colour(get("tab_inactive_background", get("chrome_background", get("background")))),
            active=colour(get("background")),
            fg=colour(get("tab_inactive_foreground", get("foreground"))),
            active_fg=colour(get("tab_active_foreground", get("foreground"))),
            accent=colour(get("palette_match", get("caret", get("foreground")))),
            line=colour(get("popup_border", get("indent_guide", get("foreground")))),
            sash=colour(get("chrome_background", get("background"))),
        )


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


@dataclass
class _Geometry:
    tabs: list[tuple[int, wx.Rect]]  # visible tab index, rect
    overflow: bool
    buttons: dict[str, wx.Rect]  # "left" / "right" (overflow only), "list"


class TabBar(wx.Control):
    """One group's tabs (owner-drawn). The tabs sit on the editor below them — the mirror of
    the Markdown Edit / Preview tabs that hang from the editor above them: the selected tab
    has the editor's background and no line at its bottom (it continues into the editor),
    rounded top corners and, in the active group, the accent line at its top; a thin line
    is the editor's top edge."""

    def __init__(self, owner: EditorTabs, group: _Group) -> None:
        super().__init__(owner, style=wx.BORDER_NONE)
        self.owner = owner
        self.group = group
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetFont(owner.tab_font)
        self.first = 0  # first visible tab (overflow)
        self.hover = -1
        self.hover_close = False
        self.drop_index: int | None = None  # insertion marker while a tab is dragged here
        self.dragging = False
        self._press: tuple[wx.Window, wx.Point] | None = None
        self._press_close: wx.Window | None = None
        self._reveal = True  # keep the selected tab visible (after selection / resize)
        self._geo: _Geometry | None = None
        self._tip = ""
        self._widths: dict[str, tuple[int, str]] = {}  # title → (tab width, drawn label)
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        self.Bind(wx.EVT_LEFT_DCLICK, self._on_left_down)
        self.Bind(wx.EVT_LEFT_UP, self._on_left_up)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_MIDDLE_UP, self._on_middle_up)
        self.Bind(wx.EVT_RIGHT_UP, self._on_right_up)
        self.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)
        self.Bind(wx.EVT_MOUSEWHEEL, self._on_wheel)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, self._on_capture_lost)

    def AcceptsFocus(self) -> bool:  # clicks select a tab; the keyboard stays in the editor
        return False

    def AcceptsFocusFromKeyboard(self) -> bool:
        return False

    # -- metrics ----------------------------------------------------------------------------
    def bar_height(self) -> int:
        return self.GetCharHeight() + self.FromDIP(14)

    def forget_metrics(self) -> None:
        """Font / DPI changed."""
        self._widths.clear()
        self.invalidate()

    def _measure(self, text: str) -> tuple[int, str]:
        got = self._widths.get(text)
        if got is None:
            limit = self.FromDIP(MAX_TEXT)
            label = text
            tw = self.GetTextExtent(text)[0]
            if tw > limit:
                dc = wx.ClientDC(self)
                dc.SetFont(self.GetFont())
                label = wx.Control.Ellipsize(text, dc, wx.ELLIPSIZE_MIDDLE, limit)
                tw = dc.GetTextExtent(label)[0]
            width = tw + self.FromDIP(PAD_L + GAP + CLOSE + PAD_R)
            if len(self._widths) > 500:
                self._widths.clear()
            got = self._widths[text] = (width, label)
        return got

    def invalidate(self, *, reveal: bool = False) -> None:
        """Tabs, titles or the selection changed: recompute and repaint (only this bar)."""
        self._geo = None
        self._reveal = self._reveal or reveal
        self.Refresh()

    def geometry(self) -> _Geometry:
        if self._geo is not None:
            return self._geo
        w, h = self.GetClientSize()
        tabs = self.group.tabs
        widths = [self._measure(t.text)[0] for t in tabs]
        button = self.FromDIP(BUTTON)
        margin = self.FromDIP(MARGIN_L)
        gap = self.FromDIP(TAB_GAP)
        avail = max(0, w - margin - button - self.FromDIP(2))
        if self._reveal and self.group.selected is not None and avail > 0:  # (laid out)
            sel = self.group.find(self.group.selected)
            self.first = tab_layout.scroll_to(widths, avail, 2 * button, gap, self.first, sel)
            self._reveal = False
        s = tab_layout.strip(widths, avail, 2 * button, gap, self.first)
        self.first = s.first
        top = self.FromDIP(TOP_GAP)
        rects = [(i, wx.Rect(margin + x, top, widths[i], max(0, h - top))) for i, x in s.xs]
        buttons = {"list": wx.Rect(w - button, top, button, max(0, h - top))}
        if s.overflow:
            buttons["left"] = wx.Rect(w - 3 * button, top, button, max(0, h - top))
            buttons["right"] = wx.Rect(w - 2 * button, top, button, max(0, h - top))
        self._geo = _Geometry(rects, s.overflow, buttons)
        return self._geo

    def close_rect(self, rect: wx.Rect) -> wx.Rect:
        size = self.FromDIP(CLOSE)
        x = rect.x + rect.width - self.FromDIP(PAD_R) - size
        return wx.Rect(x, rect.y + (rect.height - size) // 2, size, size)

    def hit(self, pt: wx.Point) -> tuple[str, int]:
        """("tab" | "close", tab index), (button name, -1) or ("", -1)."""
        geo = self.geometry()
        for name, r in geo.buttons.items():
            if r.Contains(pt):
                return name, -1
        for i, rect in geo.tabs:
            if rect.Contains(pt):
                return ("close" if self.close_rect(rect).Contains(pt) else "tab"), i
        return "", -1

    def tab_rect(self, index: int) -> wx.Rect | None:
        for i, rect in self.geometry().tabs:
            if i == index:
                return rect
        return None

    def insert_index_at(self, x: int) -> int:
        spans = [(i, r.x, r.width) for i, r in self.geometry().tabs]
        return tab_layout.insert_index(spans, x, len(self.group.tabs))

    # -- painting ---------------------------------------------------------------------------
    def _on_size(self, _evt: wx.SizeEvent) -> None:
        self.invalidate(reveal=True)

    def _on_paint(self, _evt: wx.PaintEvent) -> None:
        self.draw(wx.AutoBufferedPaintDC(self))

    def draw(self, dc: wx.DC) -> None:
        c = self.owner.colours
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(c.bar))
        dc.Clear()
        geo = self.geometry()
        g = self.group
        active_group = self.owner.is_active_group(g.gid)
        radius = self.FromDIP(5)
        accent_h = self.FromDIP(2)
        gc = wx.GraphicsContext.Create(cast(Any, dc))  # a paint or memory DC
        selected_span: tuple[int, int] | None = None
        drawn: list[tuple[int, wx.Rect, bool]] = []  # index, rect, highlighted
        for i, rect in geo.tabs:
            tab = g.tabs[i]
            selected = tab.page is g.selected
            hover = i == self.hover and not self.dragging
            if selected or hover:
                gc.SetPen(wx.TRANSPARENT_PEN)
                gc.SetBrush(wx.Brush(c.active if selected else c.hover))
                # rounded top corners; the bottom ones go below the control (hidden)
                gc.DrawRoundedRectangle(
                    rect.x, rect.y, rect.width, rect.height + radius + 2, radius
                )
            if selected:
                selected_span = (rect.x, rect.x + rect.width)
                if active_group:
                    gc.SetBrush(wx.Brush(c.accent))
                    inset = self.FromDIP(4)
                    gc.DrawRoundedRectangle(
                        rect.x + inset, rect.y, rect.width - 2 * inset, accent_h, 1
                    )
            if selected or hover:
                self._draw_close(gc, rect, hot=hover and self.hover_close, bright=selected)
            drawn.append((i, rect, selected or hover))
        self._draw_buttons(gc, geo)
        del gc  # flush the shapes before the text and lines drawn on the DC
        dc.SetFont(self.GetFont())
        th = self.GetCharHeight()
        for i, rect, lit in drawn:
            tab = g.tabs[i]
            dc.SetTextForeground(c.active_fg if lit else c.fg)
            dc.DrawText(
                self._measure(tab.text)[1],
                rect.x + self.FromDIP(PAD_L),
                rect.y + (rect.height - th) // 2,
            )
        # separators between neighbouring plain tabs
        dc.SetPen(wx.Pen(c.line))
        sep_top = self.FromDIP(TOP_GAP) + (h - self.FromDIP(TOP_GAP)) // 4
        for (_, a, lit_a), (_, b, lit_b) in itertools.pairwise(drawn):
            if not lit_a and not lit_b:
                x = a.x + a.width + (b.x - a.x - a.width) // 2
                dc.DrawLine(x, sep_top, x, h - (h - self.FromDIP(TOP_GAP)) // 4)
        # the editor's top edge, interrupted where the selected tab joins it
        if selected_span is None:
            dc.DrawLine(0, h - 1, w, h - 1)
        else:
            dc.DrawLine(0, h - 1, selected_span[0], h - 1)
            dc.DrawLine(selected_span[1], h - 1, w, h - 1)
        if self.drop_index is not None:
            self._draw_drop_marker(dc, geo)

    def _draw_close(
        self, gc: wx.GraphicsContext, rect: wx.Rect, *, hot: bool, bright: bool
    ) -> None:
        c = self.owner.colours
        r = self.close_rect(rect)
        if hot:
            gc.SetPen(wx.TRANSPARENT_PEN)
            gc.SetBrush(wx.Brush(c.close_hover))
            gc.DrawRoundedRectangle(r.x, r.y, r.width, r.height, self.FromDIP(3))
        colour = c.active_fg if bright or hot else c.fg
        gc.SetPen(gc.CreatePen(wx.GraphicsPenInfo(colour).Width(self.FromDIP(10) / 10 * 1.3)))
        inset = self.FromDIP(5)
        x0, y0 = r.x + inset, r.y + inset
        x1, y1 = r.x + r.width - inset, r.y + r.height - inset
        gc.StrokeLine(x0, y0, x1, y1)
        gc.StrokeLine(x0, y1, x1, y0)

    def _draw_buttons(self, gc: wx.GraphicsContext, geo: _Geometry) -> None:
        c = self.owner.colours
        n = len(self.group.tabs)
        last = geo.tabs[-1][0] if geo.tabs else -1
        enabled = {"left": self.first > 0, "right": 0 <= last < n - 1, "list": n > 0}
        s = self.FromDIP(3)
        for name, r in geo.buttons.items():
            colour = c.active_fg if enabled[name] else _mix(c.bar, c.fg, 0.45)
            gc.SetPen(gc.CreatePen(wx.GraphicsPenInfo(colour).Width(self.FromDIP(10) / 10 * 1.4)))
            cx, cy = r.x + r.width / 2, r.y + r.height / 2
            path = gc.CreatePath()
            if name == "left":
                path.MoveToPoint(cx + s / 2, cy - s)
                path.AddLineToPoint(cx - s / 2, cy)
                path.AddLineToPoint(cx + s / 2, cy + s)
            elif name == "right":
                path.MoveToPoint(cx - s / 2, cy - s)
                path.AddLineToPoint(cx + s / 2, cy)
                path.AddLineToPoint(cx - s / 2, cy + s)
            else:
                path.MoveToPoint(cx - s, cy - s / 2)
                path.AddLineToPoint(cx, cy + s / 2)
                path.AddLineToPoint(cx + s, cy - s / 2)
            gc.StrokePath(path)

    def _draw_drop_marker(self, dc: wx.DC, geo: _Geometry) -> None:
        assert self.drop_index is not None
        x = self.FromDIP(MARGIN_L)
        for i, rect in geo.tabs:
            if i >= self.drop_index:
                x = rect.x - self.FromDIP(TAB_GAP) // 2
                break
            x = rect.x + rect.width + self.FromDIP(TAB_GAP) // 2
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(self.owner.colours.accent))
        top = self.FromDIP(TOP_GAP)
        width = self.FromDIP(2)
        dc.DrawRectangle(x - width // 2, top, width, self.GetClientSize().height - top)

    # -- mouse ------------------------------------------------------------------------------
    def _page_at(self, index: int) -> wx.Window | None:
        tabs = self.group.tabs
        return tabs[index].page if 0 <= index < len(tabs) else None

    def _on_left_down(self, evt: wx.MouseEvent) -> None:
        self.press(evt.GetPosition())

    def press(self, pt: wx.Point) -> None:
        kind, i = self.hit(pt)
        if kind == "left":
            self.scroll(-1)
        elif kind == "right":
            self.scroll(1)
        elif kind == "list":
            self.show_list()
        elif kind == "close":
            self._press_close = self._page_at(i)
            self._capture()
        elif kind == "tab":
            page = self._page_at(i)
            if page is not None:
                self._press = (page, wx.Point(pt.x, pt.y))
                self.owner.select_page(page, focus=True)
                self._capture()

    def _capture(self) -> None:
        if not self.HasCapture():
            self.CaptureMouse()

    def _release(self) -> None:
        if self.HasCapture():
            self.ReleaseMouse()

    def _on_motion(self, evt: wx.MouseEvent) -> None:
        self.move(evt.GetPosition(), left_down=evt.LeftIsDown())

    def move(self, pt: wx.Point, *, left_down: bool = True) -> None:
        if self._press is not None and left_down:
            page, start = self._press
            if not self.dragging:
                dx = wx.SystemSettings.GetMetric(wx.SYS_DRAG_X)
                dy = wx.SystemSettings.GetMetric(wx.SYS_DRAG_Y)
                if abs(pt.x - start.x) > max(dx, 3) or abs(pt.y - start.y) > max(dy, 3):
                    self.dragging = True
                    self.hover = -1
                    self.Refresh()
            if self.dragging:
                self.owner.drag_motion(page, self.ClientToScreen(pt))
            return
        self._set_hover(pt)

    def _on_left_up(self, evt: wx.MouseEvent) -> None:
        self.release(evt.GetPosition())

    def release(self, pt: wx.Point) -> None:
        press, close, dragging = self._press, self._press_close, self.dragging
        self._press = self._press_close = None
        self.dragging = False
        self._release()
        if dragging and press is not None:
            self.owner.drag_drop(press[0], self.ClientToScreen(pt))
        elif close is not None:
            kind, i = self.hit(pt)
            if kind == "close" and self._page_at(i) is close:
                self.owner.request_close(close)
        if self:
            self._set_hover(pt)

    def _on_capture_lost(self, _evt: wx.MouseCaptureLostEvent) -> None:
        dragging = self.dragging
        self._press = self._press_close = None
        self.dragging = False
        if dragging:
            self.owner.drag_cancel()
        self.Refresh()

    def _on_middle_up(self, evt: wx.MouseEvent) -> None:
        kind, i = self.hit(evt.GetPosition())
        page = self._page_at(i)
        if kind in ("tab", "close") and page is not None:
            self.owner.request_close(page)

    def _on_right_up(self, evt: wx.MouseEvent) -> None:
        kind, i = self.hit(evt.GetPosition())
        page = self._page_at(i)
        if kind in ("tab", "close") and page is not None:
            self.owner.request_menu(page)

    def _on_leave(self, _evt: wx.MouseEvent) -> None:
        if self.hover != -1 and not self.HasCapture():
            self.hover = -1
            self.hover_close = False
            self.Refresh()

    def _on_wheel(self, evt: wx.MouseEvent) -> None:
        if self.geometry().overflow and evt.GetWheelRotation():
            self.scroll(-1 if evt.GetWheelRotation() > 0 else 1)

    def _set_hover(self, pt: wx.Point) -> None:
        kind, i = self.hit(pt)
        hover = i if kind in ("tab", "close") else -1
        hover_close = kind == "close"
        if (hover, hover_close) != (self.hover, self.hover_close):
            self.hover, self.hover_close = hover, hover_close
            self.Refresh()
        tip = ""
        if hover >= 0:
            tab = self.group.tabs[hover]
            tip = tab.tooltip or tab.text
        elif kind == "list":
            tip = "All tabs of this group"
        if tip != self._tip:
            self._tip = tip
            if tip:
                self.SetToolTip(tip)
            else:
                self.UnsetToolTip()

    # -- overflow ---------------------------------------------------------------------------
    def scroll(self, step: int) -> None:
        geo = self.geometry()
        if not geo.overflow:
            return
        last = geo.tabs[-1][0] if geo.tabs else 0
        if step > 0 and last >= len(self.group.tabs) - 1:
            return
        self.first = max(0, self.first + step)
        self.invalidate()

    def list_entries(self) -> list[tuple[str, bool]]:
        """The tab list button's menu: (title, selected) per tab of the group."""
        return [(t.text, t.page is self.group.selected) for t in self.group.tabs]

    def show_list(self) -> None:
        menu = wx.Menu()
        for i, (text, selected) in enumerate(self.list_entries()):
            item = menu.AppendCheckItem(wx.ID_ANY, text.replace("&", "&&"))
            item.Check(selected)
            menu.Bind(wx.EVT_MENU, lambda e, n=i: self.choose(n), item)
        r = self.geometry().buttons["list"]
        self.PopupMenu(menu, wx.Point(r.x, r.y + r.height))
        menu.Destroy()

    def choose(self, index: int) -> None:
        page = self._page_at(index)
        if page is not None:
            self.owner.select_page(page, focus=True)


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

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.TAB_TRAVERSAL)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.colours = TabColours.default()
        self.tab_font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))
        self.on_page_changed: Callable[[], None] | None = None
        self.on_page_close: Callable[[wx.Window], None] | None = None
        self.on_tab_menu: Callable[[int], None] | None = None
        self.drop_target_factory: Callable[[], wx.DropTarget] | None = None
        self._groups: dict[int, _Group] = {}
        self._next_gid = 0
        self._mru: list[int] = []  # group ids, most recently active last
        self._flat: list[tuple[_Group, _Tab]] | None = None
        self._pos: dict[int, int] = {}  # id(page) → index (with _flat)
        self._current: wx.Window | None = None
        self._sashes: list[Sash] = []
        self._sash_drag: tuple[Sash, wx.Point] | None = None
        self._hint: _DropHint | None = None
        self.drop: DropTarget | None = None  # while a tab is dragged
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

    def focus_group(self, direction: str) -> bool:
        """Make another group active and focus its shown tab: ``left`` / ``right`` / ``top`` /
        ``bottom`` (the neighbouring group), ``next`` / ``previous`` (display order,
        wrapping), ``last`` (the group active before the current one). False: there is no
        such group (one group, the edge of the editor area, an empty group)."""
        ids = tab_layout.leaves(self._root)
        if len(ids) < 2 or self._active not in ids:
            return False
        i = ids.index(self._active)
        target: int | None
        if direction in ("left", "right", "top", "bottom"):
            target = tab_layout.neighbour(self._root, self._active, direction)
        elif direction == "next":
            target = ids[(i + 1) % len(ids)]
        elif direction == "previous":
            target = ids[i - 1]
        elif direction == "last":
            target = self._mru[-2] if len(self._mru) > 1 else None
        else:
            raise ValueError(f"unknown direction {direction!r}")
        page = self._groups[target].selected if target in self._groups else None
        if page is None:
            return False
        self.select_page(page, focus=True)
        return True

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
        wx.CallAfter(lambda: bar.Destroy() if bar else None)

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
            wx.CallAfter(self._delete_page, page)

    def _delete_page(self, page: wx.Window) -> None:
        idx = self.GetPageIndex(page) if self else -1
        if idx >= 0:
            self.DeletePage(idx)

    def request_menu(self, page: wx.Window) -> None:
        idx = self.GetPageIndex(page)
        if idx >= 0 and self.on_tab_menu is not None:
            self.on_tab_menu(idx)

    # -- layout ---------------------------------------------------------------------------------
    def bar_height(self) -> int:
        if not self._bar_h:
            self._bar_h = self._active_g().bar.bar_height()
        return self._bar_h

    def _relayout(self) -> None:
        w, h = self.GetClientSize()
        rects, self._sashes = tab_layout.compute(self._root, (0, 0, w, h), self.FromDIP(SASH))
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
        wx.CallAfter(self._relayout)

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
        """Where ``page`` would land if dropped at ``screen_pt`` (None: nowhere)."""
        found = self._find(page)
        if found is None:
            return None
        src = found[0]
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

    def drag_motion(self, page: wx.Window, screen_pt: wx.Point) -> None:
        self._feedback(self.drop_target(page, screen_pt))

    def drag_drop(self, page: wx.Window, screen_pt: wx.Point) -> None:
        target = self.drop_target(page, screen_pt)
        self._feedback(None)
        if target is not None:
            self.apply_drop(page, target)

    def drag_cancel(self) -> None:
        self._feedback(None)

    def apply_drop(self, page: wx.Window, target: DropTarget) -> None:
        if target.kind == "split" and target.side is not None:
            self.split_page(page, target.side, target.gid)
        else:
            self.move_page(page, target.gid, target.index)
        self.select_page(page, focus=True)

    def _feedback(self, target: DropTarget | None) -> None:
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
