"""Completion popup: an owner-drawn list next to the caret that never takes the focus.

Scintilla's own autocompletion list can't be themed from wxPython (system colours on a dark
editor), so this is a ``wx.PopupWindow`` with a ``wx.VListBox``: kind badge, label with
fuzzy-match highlights, detail on the right and an optional documentation area below.

The editor keeps the keyboard focus; keys reach the popup through commands bound with the
``completion_visible`` context key (``completion.select_next`` …), see ``ui/lsp_bridge.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import wx
import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import mono_face, ui_face
from untitled3000.ui.kind_icons import badge

MAX_ROWS = 12
MIN_WIDTH, MAX_WIDTH = 320, 620
DOC_LINES = 8


@dataclass(frozen=True, slots=True)
class PopupRow:
    label: str
    detail: str = ""
    kind: str = ""  # icon key (ui/kind_icons.py)
    positions: tuple[int, ...] = ()  # matched characters of ``label``
    deprecated: bool = False
    payload: Any = None


class _List(wx.VListBox):
    def __init__(self, parent: wx.Window, popup: CompletionPopup) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.popup = popup
        self._row_h = 0

    def row_height(self) -> int:
        if not self._row_h:
            dc = wx.ClientDC(self)
            dc.SetFont(self.popup.font)
            self._row_h = dc.GetTextExtent("Ag")[1] + 6
        return self._row_h

    def OnMeasureItem(self, n: int) -> int:
        return self.row_height()

    def OnDrawBackground(self, dc: wx.DC, rect: wx.Rect, n: int) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        p = self.popup
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(p.c_selected if self.IsSelected(n) else p.c_bg))
        dc.DrawRectangle(rect)

    def OnDrawItem(self, dc: wx.DC, rect: wx.Rect, n: int) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        p = self.popup
        row = p.rows[n]
        h = rect.height
        # kind badge
        letter, badge_colour = badge(row.kind)
        dc.SetFont(p.badge_font)
        dc.SetTextForeground(colour(badge_colour))
        bw = dc.GetTextExtent(letter)[0]
        y = rect.y + (h - dc.GetCharHeight()) // 2
        dc.DrawText(letter, rect.x + 6 + (p.badge_w - bw) // 2, y)
        x = rect.x + 12 + p.badge_w
        detail_w = 0
        if row.detail:
            dc.SetFont(p.detail_font)
            detail = _ellipsize(dc, row.detail, max(60, rect.width // 2 - 20))
            detail_w = dc.GetTextExtent(detail)[0] + 14
            dc.SetTextForeground(p.c_detail)
            dc.DrawText(detail, rect.right - detail_w + 4, y)
        positions = set(row.positions)
        text, start, limit = row.label, 0, rect.right - detail_w - 6
        while start < len(text) and x < limit:
            matched = start in positions
            end = start
            while end < len(text) and (end in positions) == matched:
                end += 1
            chunk = text[start:end]
            dc.SetFont(p.bold_font if matched else p.font)
            dc.SetTextForeground(p.c_match if matched else p.c_fg)
            dc.DrawText(chunk, x, y)
            w = dc.GetTextExtent(chunk)[0]
            if row.deprecated:
                dc.SetPen(wx.Pen(p.c_detail))
                dc.DrawLine(x, y + dc.GetCharHeight() // 2, x + w, y + dc.GetCharHeight() // 2)
            x += w
            start = end


def _ellipsize(dc: wx.DC, text: str, width: int) -> str:
    if dc.GetTextExtent(text)[0] <= width:
        return text
    while text and dc.GetTextExtent(text + "…")[0] > width:
        text = text[:-1]
    return text + "…"


class CompletionPopup(wx.PopupWindow):
    def __init__(self, parent: wx.Window, theme: Theme) -> None:
        super().__init__(parent, flags=wx.BORDER_SIMPLE)
        self.rows: list[PopupRow] = []
        self.on_accept: Callable[[PopupRow], None] | None = None
        self.on_selection_changed: Callable[[PopupRow | None], None] | None = None
        self._view: stc.StyledTextCtrl | None = None
        self._anchor = 0  # byte position the popup is attached to (word start)

        self.font = wx.Font(wx.FontInfo(10).FaceName(ui_face()))
        self.bold_font = wx.Font(wx.FontInfo(10).FaceName(ui_face()).Bold())
        self.detail_font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))
        self.badge_font = wx.Font(wx.FontInfo(9).FaceName(mono_face()).Bold())
        self.badge_w = 12
        # text widths by (is_detail, text): the fonts never change, and the same labels come
        # back after every key typed (the list is filtered again)
        self._widths: dict[tuple[bool, str], int] = {}

        self.list = _List(self, self)
        self.doc = wx.TextCtrl(
            self, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_NO_VSCROLL | wx.BORDER_NONE
        )
        self.doc.SetFont(self.detail_font)
        self.doc.Hide()
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self.list, 1, wx.EXPAND)
        s.Add(self.doc, 0, wx.EXPAND | wx.ALL, 4)
        self.SetSizer(s)
        self.apply_theme(theme)
        self.list.Bind(wx.EVT_LISTBOX, lambda e: self._selection_changed())
        self.list.Bind(wx.EVT_LEFT_DCLICK, lambda e: self.accept())

    def apply_theme(self, theme: Theme) -> None:
        bg = theme.color("background")
        fg = theme.color("foreground")
        self.c_bg = colour(theme.color("popup_background", bg))
        self.c_fg = colour(theme.color("popup_foreground", fg))
        self.c_selected = colour(theme.color("popup_selected", theme.color("selection")))
        self.c_match = colour(theme.color("popup_match", fg))
        self.c_detail = colour(theme.color("popup_detail", fg))
        border = colour(theme.color("popup_border", fg))
        self.SetBackgroundColour(border)
        for w in (self.list, self.doc):
            w.SetBackgroundColour(self.c_bg)
        self.doc.SetForegroundColour(self.c_detail)
        self.list.Refresh()

    # -- public -----------------------------------------------------------------------------
    @property
    def visible(self) -> bool:
        return bool(self) and self.IsShown()

    @property
    def view(self) -> stc.StyledTextCtrl | None:
        return self._view if self.visible else None

    @property
    def anchor(self) -> int:
        return self._anchor

    def show_rows(
        self, view: stc.StyledTextCtrl, anchor: int, rows: Sequence[PopupRow], selected: int = 0
    ) -> None:
        """Show (or update) the list for ``view``, aligned with byte position ``anchor``."""
        if not rows:
            self.dismiss()
            return
        self._view, self._anchor = view, anchor
        keep = self.selected_row() if self.visible else None
        self.rows = list(rows)
        self.list.SetItemCount(len(self.rows))
        if keep is not None and selected == 0:
            # keep the highlighted item while the user types, if it survived the filter
            for i, r in enumerate(self.rows):
                if r.label == keep.label and r.kind == keep.kind:
                    selected = i
                    break
        self.list.SetSelection(max(0, min(selected, len(self.rows) - 1)))
        self._place()
        if not self.IsShown():
            self.Show()
        self.list.Refresh()
        self._selection_changed()

    def set_doc(self, text: str) -> None:
        text = text.strip()
        if not text:
            if self.doc.IsShown():
                self.doc.Hide()
                self._place()
            return
        self.doc.ChangeValue(text)
        if not self.doc.IsShown():
            self.doc.Show()
        self._place()

    def dismiss(self) -> None:
        if self and self.IsShown():
            self.Hide()
        self._view = None
        self.rows = []

    def selected_row(self) -> PopupRow | None:
        i = self.list.GetSelection()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def move(self, delta: int) -> None:
        n = len(self.rows)
        if not n:
            return
        cur = self.list.GetSelection()
        # single steps wrap around (like most editors), pages stop at the ends
        new = (cur + delta) % n if abs(delta) == 1 else max(0, min(n - 1, cur + delta))
        self.list.SetSelection(new)
        self._selection_changed()

    def page(self, direction: int) -> None:
        self.move(direction * (MAX_ROWS - 1))

    def accept(self) -> None:
        row = self.selected_row()
        if row is not None and self.on_accept is not None:
            self.on_accept(row)

    # -- internals --------------------------------------------------------------------------
    def _selection_changed(self) -> None:
        if self.on_selection_changed is not None:
            self.on_selection_changed(self.selected_row())

    def _place(self) -> None:
        view = self._view
        if view is None:
            return
        dc = wx.ClientDC(self.list)
        widths = self._widths
        if len(widths) > 4000:
            widths.clear()

        def width_of(text: str, detail: bool) -> int:
            w = widths.get((detail, text))
            if w is None:
                dc.SetFont(self.detail_font if detail else self.font)
                w = widths[(detail, text)] = dc.GetTextExtent(text)[0]
            return w

        widest = 0
        for row in self.rows[:200]:
            w = width_of(row.label, False)
            if row.detail:
                w += min(width_of(row.detail, True), MAX_WIDTH // 2) + 24
            widest = max(widest, w)
        width = max(MIN_WIDTH, min(MAX_WIDTH, widest + self.badge_w + 40))
        rows_h = min(MAX_ROWS, len(self.rows)) * self.list.row_height()
        doc_h = 0
        if self.doc.IsShown():
            doc_h = (
                min(DOC_LINES, max(1, self.doc.GetNumberOfLines())) * (self.doc.GetCharHeight() + 1)
                + 10
            )
            self.doc.SetMinSize(wx.Size(-1, doc_h - 8))
        height = rows_h + doc_h + 2

        pt = view.PointFromPosition(self._anchor)
        line_h = view.TextHeight(view.LineFromPosition(self._anchor))
        below = view.ClientToScreen(wx.Point(pt.x - self.badge_w - 14, pt.y + line_h + 2))
        display = wx.Display(max(0, wx.Display.GetFromWindow(view))).GetClientArea()
        x = max(display.x, min(below.x, display.right - width))
        y = below.y
        if y + height > display.bottom:  # no room below the line: open above it
            y = view.ClientToScreen(wx.Point(0, pt.y - 2)).y - height
        self.SetSize(x, y, width, height)
        self.Layout()
