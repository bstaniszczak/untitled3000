"""Quick panel: the shared popup for the command palette (and later Goto Anything, project
switcher). Text field + owner-drawn virtual list with fuzzy-match highlighting."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import wx

from untitled3000.core.async_bridge import Dispatcher
from untitled3000.core.fuzzy import Match, fuzzy_filter
from untitled3000.core.theme import Theme
from untitled3000.ui.deferred import post_alive
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import ui_face

MAX_ROWS = 14


@dataclass(frozen=True)
class QuickItem:
    text: str
    hint: str = ""  # right-aligned (e.g. key binding)
    payload: Any = None
    detail: str = ""  # a dimmer second line (any item with one makes every row two lines)
    tooltip: str = ""  # shown when the mouse rests on the row (e.g. the full text)
    alert: bool = False  # drawn in the error colour (a failed command …)


class _ResultList(wx.VListBox):
    def __init__(self, parent: wx.Window, panel: QuickPanel) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.panel = panel
        self._row_h = 0
        self._detail_h = 0
        self._tip_row = -1
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEAVE_WINDOW, lambda e: self._set_tip(-1))

    def row_height(self) -> int:
        if not self._row_h:
            dc = wx.ClientDC(self)
            dc.SetFont(self.panel.font)
            self._row_h = dc.GetTextExtent("Ag")[1] + 10
            dc.SetFont(self.panel.hint_font)
            self._detail_h = dc.GetTextExtent("Ag")[1] + 2
        return self._row_h + (self._detail_h if self.panel.two_line else 0)

    def OnMeasureItem(self, n: int) -> int:
        return self.row_height()

    def OnDrawBackground(self, dc: wx.DC, rect: wx.Rect, n: int) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        p = self.panel
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(p.c_selected if self.IsSelected(n) else p.c_bg))
        dc.DrawRectangle(rect)

    def OnDrawItem(self, dc: wx.DC, rect: wx.Rect, n: int) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        p = self.panel
        item, match = p.results[n]
        dc.SetFont(p.font)
        x = rect.x + 10
        y = rect.y + 5 if p.two_line else rect.y + (rect.height - dc.GetCharHeight()) // 2
        hint_w = 0
        if item.hint:
            dc.SetFont(p.hint_font)
            hint_w = dc.GetTextExtent(item.hint)[0] + 16
            dc.SetTextForeground(p.c_hint)
            dc.DrawText(item.hint, rect.right - hint_w + 6, y)
            dc.SetFont(p.font)
        positions = set(match.positions) if match else set()
        fg = p.c_alert if item.alert else p.c_fg
        text = item.text
        limit = rect.right - hint_w - 8
        if not positions and dc.GetTextExtent(text)[0] > limit - x:
            # too long: keep its start and its end ("glab api projects/…?state=opened")
            dc.SetTextForeground(fg)
            dc.DrawText(wx.Control.Ellipsize(text, dc, wx.ELLIPSIZE_MIDDLE, limit - x), x, y)
        else:
            # draw runs of matched / unmatched characters
            run_start = 0
            while run_start < len(text) and x < limit:
                matched = run_start in positions
                end = run_start
                while end < len(text) and (end in positions) == matched:
                    end += 1
                chunk = text[run_start:end]
                dc.SetFont(p.bold_font if matched else p.font)
                dc.SetTextForeground(p.c_match if matched else fg)
                dc.DrawText(chunk, x, y)
                x += dc.GetTextExtent(chunk)[0]
                run_start = end
        if p.two_line and item.detail:
            dc.SetFont(p.hint_font)
            dc.SetTextForeground(p.c_alert if item.alert else p.c_hint)
            width = rect.width - 28
            line = wx.Control.Ellipsize(item.detail, dc, wx.ELLIPSIZE_MIDDLE, width)
            dc.DrawText(line, rect.x + 18, y + dc.GetCharHeight() + 4)

    def _on_motion(self, evt: wx.MouseEvent) -> None:
        self._set_tip(self.VirtualHitTest(evt.GetPosition().y))
        evt.Skip()

    def _set_tip(self, row: int) -> None:
        if row == self._tip_row:
            return
        self._tip_row = row
        results = self.panel.results
        tip = results[row][0].tooltip if 0 <= row < len(results) else ""
        if tip:
            self.SetToolTip(tip)
        else:
            self.UnsetToolTip()

    def tooltip_row(self) -> int:
        return self._tip_row


class QuickPanel(wx.Frame):
    def __init__(self, parent: wx.Frame, theme: Theme, dispatcher: Dispatcher) -> None:
        super().__init__(
            parent,
            style=wx.FRAME_FLOAT_ON_PARENT | wx.FRAME_NO_TASKBAR | wx.BORDER_SIMPLE,
        )
        self._dispatcher = dispatcher
        self.items: list[QuickItem] = []
        self.results: list[tuple[QuickItem, Match | None]] = []
        self.two_line = False  # some item has a detail line
        self._on_select: Callable[[QuickItem], None] | None = None
        self._restore_focus: wx.Window | None = None
        self.anchor: wx.Window | None = None  # placed over it (default: the parent)

        self.font = wx.Font(wx.FontInfo(10).FaceName(ui_face()))
        self.bold_font = wx.Font(wx.FontInfo(10).FaceName(ui_face()).Bold())
        self.hint_font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))

        self.panel = wx.Panel(self)
        self.input = wx.TextCtrl(self.panel, style=wx.BORDER_SIMPLE | wx.TE_PROCESS_ENTER)
        self.input.SetFont(wx.Font(wx.FontInfo(11).FaceName(ui_face())))
        self.list = _ResultList(self.panel, self)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self.input, 0, wx.EXPAND | wx.ALL, 6)
        s.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        self.panel.SetSizer(s)
        self.apply_theme(theme)

        self.input.Bind(wx.EVT_TEXT, lambda e: self._refilter())
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.list.Bind(wx.EVT_LEFT_DCLICK, lambda e: self._accept())
        self.list.Bind(wx.EVT_LISTBOX, lambda e: self._highlight_changed())
        self._filter_fn: Callable[[str], list[tuple[QuickItem, Match | None]]] | None = None
        self._on_highlight: Callable[[QuickItem | None], None] | None = None
        self._on_cancel: Callable[[], None] | None = None
        self._last_highlight: object = None
        self.Bind(wx.EVT_ACTIVATE, self._on_activate)

    def apply_theme(self, theme: Theme) -> None:
        self.c_bg = colour(theme.color("palette_background", theme.color("background")))
        self.c_fg = colour(theme.color("palette_foreground", theme.color("foreground")))
        self.c_selected = colour(theme.color("palette_selected", theme.color("selection")))
        self.c_match = colour(theme.color("palette_match", theme.color("foreground")))
        self.c_hint = colour(theme.color("palette_hint", theme.color("foreground")))
        self.c_alert = colour(theme.color("diagnostic_error", "#f14c4c"))
        for w in (self, self.panel, self.list):
            w.SetBackgroundColour(self.c_bg)
        self.input.SetBackgroundColour(colour(theme.color("background")))
        self.input.SetForegroundColour(self.c_fg)
        self.list.Refresh()

    # -- public -----------------------------------------------------------------------------
    def show(
        self,
        items: Sequence[QuickItem],
        on_select: Callable[[QuickItem], None],
        *,
        placeholder: str = "",
        initial: str = "",
        filter_fn: Callable[[str], list[tuple[QuickItem, Match | None]]] | None = None,
        on_highlight: Callable[[QuickItem | None], None] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        """Show the panel.

        ``filter_fn(query)`` replaces the default fuzzy filter over ``items`` (Goto Anything
        feeds its own matcher); ``on_highlight(item)`` runs when the selected row changes
        (previews); ``on_cancel()`` when the panel closes without a choice.
        """
        self.items = list(items)
        self.two_line = any(it.detail for it in self.items)
        self._on_select = on_select
        self._filter_fn = filter_fn
        self._on_highlight = on_highlight
        self._on_cancel = on_cancel
        self._last_highlight = None
        self._restore_focus = wx.Window.FindFocus()
        self.input.SetHint(placeholder)
        self.input.ChangeValue(initial)
        self._refilter()
        self._place()
        self.Show()
        self.Raise()
        self.input.SetFocus()
        self.input.SetInsertionPointEnd()

    def dismiss(self, *, restore_focus: bool = True, accepted: bool = False) -> None:
        if not self.IsShown():
            return
        self.Hide()
        target = self._restore_focus
        self._restore_focus = None
        cancel = getattr(self, "_on_cancel", None)
        self._on_cancel = None
        if not accepted and cancel is not None:
            cancel()
        elif restore_focus and target:
            target.SetFocus()

    # -- internals --------------------------------------------------------------------------
    def _place(self) -> None:
        anchor = self.anchor
        parent = anchor if anchor else self.GetParent()
        client = parent.GetClientRect()
        origin = parent.ClientToScreen(client.GetTopLeft())
        width = min(680, max(360, int(client.width * 0.55)))
        rows = min(MAX_ROWS, max(1, len(self.results)))
        height = self.input.GetBestSize().height + 18 + rows * self.list.row_height()
        self.SetSize(origin.x + (client.width - width) // 2, origin.y + 8, width, height)
        self.panel.Layout()

    def _refilter(self) -> None:
        raw = self.input.GetValue()
        q = raw.strip()
        filter_fn = getattr(self, "_filter_fn", None)
        if filter_fn is not None:
            self.results = list(filter_fn(raw))
        elif q:
            self.results = list(fuzzy_filter(q, self.items, key=lambda it: it.text))
        else:
            self.results = [(it, None) for it in self.items]
        self.list.SetItemCount(len(self.results))
        self.list.RefreshAll()  # row heights: one or two lines
        self.list.SetSelection(0 if self.results else -1)
        if self.IsShown():
            self._place()
        self._highlight_changed()

    def refresh(self) -> None:
        """Re-run the filter (e.g. results that arrived asynchronously)."""
        if self.IsShown():
            self._refilter()

    def replace_items(
        self, items: Sequence[QuickItem], *, owner: Callable[[QuickItem], None]
    ) -> bool:
        """Swap in ``items`` (entries that arrived asynchronously) if the panel is still open
        for the ``on_select`` callback ``owner``; the query and the highlighted entry stay.
        ``False`` (nothing changed) when the panel was closed or reused meanwhile."""
        if not self.IsShown() or self._on_select is not owner:
            return False
        keep = self.selected_item()
        self.items = list(items)
        self.two_line = any(it.detail for it in self.items)
        self._refilter()
        if keep is not None:
            for i, (item, _m) in enumerate(self.results):
                if item == keep:
                    self.list.SetSelection(i)
                    self._highlight_changed()
                    break
        return True

    def selected_item(self) -> QuickItem | None:
        idx = self.list.GetSelection()
        return self.results[idx][0] if 0 <= idx < len(self.results) else None

    def _highlight_changed(self) -> None:
        cb = getattr(self, "_on_highlight", None)
        if cb is None:
            return
        item = self.selected_item()
        if item is not self._last_highlight:
            self._last_highlight = item
            cb(item)

    def _move(self, delta: int) -> None:
        n = len(self.results)
        if not n:
            return
        cur = self.list.GetSelection()
        cur = 0 if cur < 0 else cur
        new = max(0, min(n - 1, cur + delta))
        self.list.SetSelection(new)  # VListBox scrolls the selection into view
        self._highlight_changed()

    def _accept(self) -> None:
        item = self.selected_item()
        if item is None:
            return
        cb = self._on_select
        self.dismiss(accepted=True)
        if cb is not None:
            post_alive(self._dispatcher, None, cb, item)

    def _on_key(self, evt: wx.KeyEvent) -> None:
        code = evt.GetKeyCode()
        page = max(1, MAX_ROWS - 1)
        if code == wx.WXK_ESCAPE:
            self.dismiss()
        elif code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._accept()
        elif code in (wx.WXK_DOWN, wx.WXK_NUMPAD_DOWN):
            self._move(1)
        elif code in (wx.WXK_UP, wx.WXK_NUMPAD_UP):
            self._move(-1)
        elif code in (wx.WXK_PAGEDOWN, wx.WXK_NUMPAD_PAGEDOWN):
            self._move(page)
        elif code in (wx.WXK_PAGEUP, wx.WXK_NUMPAD_PAGEUP):
            self._move(-page)
        else:
            evt.Skip()

    def keep_focus(self) -> None:
        """Take the keyboard focus back (e.g. after a preview tab was shown behind us)."""
        if self.IsShown():
            self.Raise()
            self.input.SetFocus()

    def _on_activate(self, evt: wx.ActivateEvent) -> None:
        if not evt.GetActive() and self.IsShown():
            # clicking elsewhere closes the panel — but only if the focus really went away
            # (showing a preview tab briefly activates the main window, then we take it back)
            post_alive(self._dispatcher, self, self._maybe_dismiss)
        evt.Skip()

    def _maybe_dismiss(self) -> None:
        if not self or not self.IsShown():
            return
        focus = wx.Window.FindFocus()
        if focus is not None and focus.GetTopLevelParent() is self:
            return
        self.dismiss(restore_focus=False)
