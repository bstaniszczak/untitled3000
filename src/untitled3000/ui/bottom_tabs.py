"""Owner-drawn tabs at the bottom of a view, in the style of the editor tabs: they *hang*
from the content above them (the active tab has the content's background and no top border).

Used by a tab's preview bar (*Edit* | *<preview title>*, ``ui/editor/previews.py``) and by
the Terminal pane (*Console* | *Agent changes*, ``ui/terminal/pane.py``). The keys are the
caller's; a click calls ``on_select(key)`` — the caller decides and then calls
:meth:`BottomTabs.select`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import wx

from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import ui_face

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme


class BottomTabs[K: str](wx.Control):
    """A row of tabs ``(key, label)``; one of them is selected."""

    def __init__(
        self, parent: wx.Window, on_select: Callable[[K], None], labels: Sequence[tuple[K, str]]
    ) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS)
        self.on_select = on_select
        self.labels: tuple[tuple[K, str], ...] = tuple(labels)
        self.selected: K = self.labels[0][0]
        self._rects: list[tuple[K, wx.Rect]] = []
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))
        self.c_bg = wx.Colour("#2b2d30")
        self.c_active = wx.Colour("#1e1f22")
        self.c_fg = wx.Colour("#9da0a8")
        self.c_active_fg = wx.Colour("#e8e8e8")
        self.c_accent = wx.Colour("#4fa6ff")
        self.c_line = wx.Colour("#3c3f45")
        dc = wx.ClientDC(self)
        dc.SetFont(self.font)
        self._h = dc.GetTextExtent("Ag")[1] + 12
        self.SetMinSize(wx.Size(-1, self._h))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_click)

    def set_labels(self, labels: Sequence[tuple[K, str]]) -> None:
        new = tuple(labels)
        if new != self.labels:
            self.labels = new
            self.InvalidateBestSize()
            self.Refresh()

    def DoGetBestSize(self) -> wx.Size:  # pyright: ignore[reportIncompatibleMethodOverride]
        dc = wx.ClientDC(self)
        dc.SetFont(self.font)
        w = sum(dc.GetTextExtent(label)[0] + 29 for _, label in self.labels)
        return wx.Size(w, self._h)

    def apply_theme(self, theme: Theme) -> None:
        get = theme.color
        self.c_bg = colour(
            get("tab_inactive_background", get("chrome_background", get("background")))
        )
        self.c_fg = colour(get("tab_inactive_foreground", get("foreground")))
        self.c_active_fg = colour(get("tab_active_foreground", get("foreground")))
        self.c_accent = colour(get("palette_match", get("caret", get("foreground"))))
        self.c_line = colour(get("popup_border", get("indent_guide", get("foreground"))))
        # the active tab continues the content above: the same background
        self.c_active = colour(get("background"))
        self.Refresh()

    def select(self, key: K) -> None:
        if key != self.selected:
            self.selected = key
            self.Refresh()

    def tab_rect(self, key: K) -> wx.Rect | None:
        """Where the tab was painted last (None: not painted yet / no such tab)."""
        return next((rect for k, rect in self._rects if k == key), None)

    def _on_paint(self, _evt: wx.PaintEvent) -> None:
        """Tabs hang *from the content* above them: the active tab has its background and no
        border at the top (it continues it), rounded bottom corners and the accent line at
        its bottom; a thin line separates the content from the rest."""
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(self.c_bg))
        dc.Clear()
        dc.SetFont(self.font)
        gc = wx.GraphicsContext.Create(dc)
        x = 6
        self._rects = []
        active_span: tuple[int, int] | None = None
        tab_h = h - 3  # a small gap below: the tabs hang, they don't sit on the status bar
        for key, label in self.labels:
            tw = dc.GetTextExtent(label)[0] + 28
            rect = wx.Rect(x, 0, tw, tab_h)
            self._rects.append((key, rect))
            active = key == self.selected
            if active:
                active_span = (x, x + tw)
                gc.SetPen(wx.TRANSPARENT_PEN)
                gc.SetBrush(wx.Brush(self.c_active))
                # rounded bottom corners; the top corners go above the control (hidden)
                gc.DrawRoundedRectangle(x, -6, tw, tab_h + 6, 5)
                gc.SetBrush(wx.Brush(self.c_accent))
                gc.DrawRoundedRectangle(x + 4, tab_h - 2, tw - 8, 2, 1)
            dc.SetTextForeground(self.c_active_fg if active else self.c_fg)
            th = dc.GetTextExtent(label)[1]
            dc.DrawText(label, x + 14, (tab_h - th) // 2)
            x += tw + 2
        # the content's bottom edge, interrupted where the active tab joins it
        dc.SetPen(wx.Pen(self.c_line))
        if active_span is None:
            dc.DrawLine(0, 0, w, 0)
        else:
            dc.DrawLine(0, 0, active_span[0], 0)
            dc.DrawLine(active_span[1], 0, w, 0)

    def _on_click(self, evt: wx.MouseEvent) -> None:
        for key, rect in self._rects:
            if rect.Contains(evt.GetPosition()):
                self.on_select(key)
                return
