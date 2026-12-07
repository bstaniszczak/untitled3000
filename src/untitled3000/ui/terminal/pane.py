"""The Terminal pane (AUI pane ``terminal``): a strip of terminal tabs + the web view.

The strip shows the **current project's** terminals (a parked project's terminals keep
running, hidden): click = show, middle click = kill / close, right click = its menu; at
the right end ``+`` (a new terminal with the project's default profile), ``▾`` (the profile
list) and ``✕`` (kill the shown terminal). Exited terminals stay until closed, marked.

Built lazily: until the first terminal the pane holds only the strip and a hint — the web
view (and xterm.js) is created with the first terminal (startup budget).

**Views of a tab.** A terminal's tab can show something else in place of its console: the
windows given to :meth:`TerminalPane.add_extra` (children of the pane, hidden until chosen).
While the shown terminal has such views the pane has tabs at its bottom (*Console* | …,
``ui/bottom_tabs.py``); the manager decides which exist and which is shown
(:meth:`TerminalPane.show_views`). The console's web view is only hidden, never destroyed:
the terminal keeps running.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.terminal_views import CONSOLE, CONSOLE_TITLE
from untitled3000.core.theme import Theme
from untitled3000.ui.bottom_tabs import BottomTabs

if TYPE_CHECKING:
    from untitled3000.ui.terminal.view import TerminalView

BUTTONS = (("+", "new"), ("▾", "profiles"), ("✕", "kill"))
PAD_X = 10
GAP = 2


@dataclass
class TabItem:
    id: str
    label: str
    running: bool
    claude: bool = False
    tooltip: str = ""  # shown while the mouse is over the tab


class TabStrip(wx.Panel):
    """Owner-drawn tab strip (themeable, unlike native buttons)."""

    def __init__(self, parent: wx.Window, on_action: Callable[[str, str | None], None]) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.FULL_REPAINT_ON_RESIZE)
        self.on_action = on_action  # (action, terminal id): select / close / menu / new …
        self.items: list[TabItem] = []
        self.active: str | None = None
        self._rects: list[tuple[wx.Rect, str, str | None]] = []
        self._colors = {
            "bg": wx.Colour("#2b2d30"),
            "fg": wx.Colour("#9da0a8"),
            "active_bg": wx.Colour("#1e1f22"),
            "active_fg": wx.Colour("#e8e8e8"),
            "dim": wx.Colour("#6e7681"),
            "accent": wx.Colour("#4fa6ff"),
        }
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        h = self.GetCharHeight() + 10
        self.SetMinSize((-1, h))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_LEFT_DOWN, lambda e: self._click(e, "select"))
        self.Bind(wx.EVT_MIDDLE_DOWN, lambda e: self._click(e, "close"))
        self.Bind(wx.EVT_RIGHT_DOWN, lambda e: self._click(e, "menu"))
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEAVE_WINDOW, lambda e: self._show_tip(""))
        self._tip = ""

    def set_items(self, items: list[TabItem], active: str | None) -> None:
        self.items, self.active = items, active
        self.Refresh()

    def apply_theme(self, theme: Theme) -> None:
        c = theme.color
        self._colors = {
            "bg": wx.Colour(c("chrome_background", "#2b2d30")),
            "fg": wx.Colour(c("tab_inactive_foreground", "#9da0a8")),
            "active_bg": wx.Colour(c("tab_active_background", c("background", "#1e1f22"))),
            "active_fg": wx.Colour(c("tab_active_foreground", "#e8e8e8")),
            "dim": wx.Colour(c("gutter_foreground", "#6e7681")),
            "accent": wx.Colour(c("palette_match", "#4fa6ff")),
        }
        self.Refresh()

    def tab_rect(self, tid: str) -> wx.Rect | None:
        for rect, kind, ref in self._rects:
            if kind == "tab" and ref == tid:
                return rect
        return None

    def button_rect(self, action: str) -> wx.Rect | None:
        for rect, kind, ref in self._rects:
            if kind == "button" and ref == action:
                return rect
        return None

    def _label(self, it: TabItem) -> str:
        return it.label if it.running else f"{it.label} (exited)"

    def _on_paint(self, _evt: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        col = self._colors
        dc.SetBackground(wx.Brush(col["bg"]))
        dc.Clear()
        dc.SetFont(self.GetFont())
        self._rects = []
        x = 0
        for it in self.items:
            text = self._label(it)
            tw, th = dc.GetTextExtent(text)
            rect = wx.Rect(x, 0, tw + 2 * PAD_X, h)
            active = it.id == self.active
            if active:
                dc.SetBrush(wx.Brush(col["active_bg"]))
                dc.SetPen(wx.TRANSPARENT_PEN)
                dc.DrawRectangle(rect)
                dc.SetPen(wx.Pen(col["accent"], 2))
                dc.DrawLine(rect.x, h - 1, rect.Right, h - 1)
            fg = col["dim"] if not it.running else col["active_fg"] if active else col["fg"]
            dc.SetTextForeground(fg)
            dc.DrawText(text, rect.x + PAD_X, (h - th) // 2)
            self._rects.append((rect, "tab", it.id))
            x = rect.Right + GAP
        bx = w
        for glyph, action in reversed(BUTTONS):
            tw, th = dc.GetTextExtent(glyph)
            rect = wx.Rect(bx - tw - 2 * 8, 0, tw + 16, h)
            dc.SetTextForeground(col["fg"])
            dc.DrawText(glyph, rect.x + 8, (h - th) // 2)
            self._rects.append((rect, "button", action))
            bx = rect.x

    def tooltip_at(self, pos: wx.Point) -> str:
        for rect, kind, ref in self._rects:
            if kind == "tab" and rect.Contains(pos):
                return next((it.tooltip for it in self.items if it.id == ref), "")
        return ""

    def _on_motion(self, evt: wx.MouseEvent) -> None:
        self._show_tip(self.tooltip_at(evt.GetPosition()))
        evt.Skip()

    def _show_tip(self, tip: str) -> None:
        if tip != self._tip:
            self._tip = tip
            if tip:
                self.SetToolTip(tip)
            else:
                self.UnsetToolTip()

    def _click(self, evt: wx.MouseEvent, action: str) -> None:
        pos = evt.GetPosition()
        for rect, kind, ref in self._rects:
            if not rect.Contains(pos):
                continue
            if kind == "button":
                if action == "select":
                    self.on_action(ref or "", None)
            else:
                self.on_action(action, ref)
            return
        if action == "menu":
            self.on_action("pane_menu", None)


class TerminalPane(wx.Panel):
    def __init__(self, parent: wx.Window, on_action: Callable[[str, str | None], None]) -> None:
        super().__init__(parent)
        self.strip = TabStrip(self, on_action)
        self.hint = wx.StaticText(
            self, label="No terminal yet — press + (or Terminal: New Terminal) to start one."
        )
        self.view: TerminalView | None = None
        #: the windows shown in place of the console, by key (:meth:`add_extra`)
        self.extras: dict[str, wx.Window] = {}
        #: what the body shows now: :data:`CONSOLE` or the key of an extra
        self.shown_view = CONSOLE
        self.view_tabs = BottomTabs[str](
            self, lambda key: on_action("view", key), ((CONSOLE, CONSOLE_TITLE),)
        )
        self.view_tabs.Hide()
        self._body = wx.BoxSizer(wx.VERTICAL)  # the console and the extras: one is shown
        self._sizer = wx.BoxSizer(wx.VERTICAL)
        self._sizer.Add(self.strip, 0, wx.EXPAND)
        self._sizer.Add(self.hint, 0, wx.ALL, 12)
        self._sizer.Add(self._body, 1, wx.EXPAND)
        self._sizer.Add(self.view_tabs, 0, wx.EXPAND)
        self.SetSizer(self._sizer)

    def attach_view(self, view: TerminalView) -> None:
        if self.view is not None:
            return
        self.view = view
        self.hint.Hide()
        self._body.Add(view, 1, wx.EXPAND)
        view.Show(self.shown_view == CONSOLE)
        self.Layout()

    def add_extra(self, key: str, window: wx.Window) -> None:
        """A view that can replace the console of a tab (``window``: a child of this pane).
        Hidden until :meth:`show_views` selects it."""
        window.Hide()
        self.extras[key] = window
        self._body.Add(window, 1, wx.EXPAND)

    def remove_extra(self, key: str) -> None:
        window = self.extras.pop(key, None)
        if window is not None:
            self._body.Detach(window)
            window.Hide()
            if self.shown_view == key:
                self.show_views((), CONSOLE)

    def show_views(self, labels: Sequence[tuple[str, str]], selected: str) -> None:
        """The bottom tabs of the shown terminal — ``(key, label)``, the console first; fewer
        than two: no tabs — and the view its body shows (``selected``; an unknown key shows
        the console)."""
        if selected != CONSOLE and selected not in self.extras:
            selected = CONSOLE
        bar = len(labels) > 1
        if bar:
            self.view_tabs.set_labels(labels)
            self.view_tabs.select(selected)
        if selected == self.shown_view and bar == self.view_tabs.IsShown():
            if bar:
                self._sizer.Layout()  # a label may have changed its width
            return
        self.shown_view = selected
        self.view_tabs.Show(bar)
        if self.view is not None:
            self.view.Show(selected == CONSOLE)
        for key, window in self.extras.items():
            window.Show(key == selected)
        self.Layout()

    def set_hint(self, text: str) -> None:
        self.hint.SetLabel(text)
        self.Layout()

    def apply_theme(self, theme: Theme) -> None:
        bg = wx.Colour(theme.color("background", "#1e1f22"))
        self.SetBackgroundColour(bg)
        self.hint.SetForegroundColour(wx.Colour(theme.color("foreground", "#d4d4d4")))
        self.hint.SetBackgroundColour(bg)
        self.strip.apply_theme(theme)
        self.view_tabs.apply_theme(theme)
        if self.view is not None:
            self.view.SetBackgroundColour(bg)
        self.Refresh()

    def popup(self, entries: list[tuple[str, Any]], pos: wx.Point | None = None) -> None:
        """A context menu of ``(label, callback)`` entries (``("-", None)`` = separator)."""
        menu = wx.Menu()
        for label, fn in entries:
            if label == "-":
                menu.AppendSeparator()
                continue
            item = menu.Append(wx.ID_ANY, label)
            if fn is None:
                item.Enable(False)
            else:
                menu.Bind(wx.EVT_MENU, lambda e, f=fn: f(), item)
        self.PopupMenu(menu, pos if pos is not None else self.ScreenToClient(wx.GetMousePosition()))
        menu.Destroy()
