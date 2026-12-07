"""The tab bar of one editor tab group: :class:`TabBar` (owner-drawn tabs, hit-testing, hover /
close button, tooltips, overflow, tab drag start) and :class:`TabColours` (its palette).

Split out of ``ui/tabs.py`` (which re-exports both names); the container,
:class:`~untitled3000.ui.tabs.EditorTabs`, owns the bars and decides where a dragged tab lands.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import wx

from untitled3000.core import tab_layout

if TYPE_CHECKING:
    from untitled3000.ui.tabs import EditorTabs, _Group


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


def _mix(a: wx.Colour, b: wx.Colour, t: float) -> wx.Colour:
    return wx.Colour(
        round(a.Red() + (b.Red() - a.Red()) * t),
        round(a.Green() + (b.Green() - a.Green()) * t),
        round(a.Blue() + (b.Blue() - a.Blue()) * t),
    )


@dataclass
class TabColours:
    """The Markdown Edit / Preview tab colours (``ui.bottom_tabs.BottomTabs.apply_theme``)."""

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
