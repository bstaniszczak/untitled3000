"""Sticky scroll: the headers of the enclosing scopes pinned over the top of an editor view.

:class:`StickyScroll` belongs to one :class:`~untitled3000.ui.editor.view.EditorView` (a view
moved to another window is a new view with a new one). It reads the scopes from Scintilla's
fold levels, decides with ``core.sticky_scroll`` which header lines to pin and shows them in
a :class:`StickyPanel`: a light window **next to** the view (a sibling in the view's parent,
raised over it), not a child of it: the Scintilla window is drawn with Direct2D, which
paints over its own child windows. The panel paints the header lines with the editor's
fonts and the syntax colours read from the document's style bytes (no second Scintilla).

Cost: nothing exists while the feature is off (``EditorView`` keeps no object). The panel
window is created when the first header is needed. Per ``EVT_STC_UPDATEUI`` see
:meth:`StickyScroll.on_update_ui`. Design notes: ``docs/dev/editor-tabs.md``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import wx
import wx.stc as stc

from untitled3000.core import sticky_scroll as core
from untitled3000.ui.editor import styling

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView

# a header longer than this is clipped (bytes of the line read from the document)
MAX_LINE_BYTES = 1000
# rows re-checked after moving the caret out from under the panel
_CARET_ROUNDS = 3

# (document line, text bytes, one style byte per text byte)
Row = tuple[int, bytes, bytes]


class StickyPanel(wx.Window):
    """The pinned lines. Paints from the rows its :class:`StickyScroll` hands over; never
    takes the keyboard focus; a click jumps to the header, the wheel scrolls the editor."""

    def __init__(self, parent: wx.Window, ctl: StickyScroll) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.ctl = ctl
        self.rows: list[Row] = []
        self.line_height = 16
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        self._fonts: dict[int, wx.Font] = {}
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_ERASE_BACKGROUND, lambda e: None)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        self.Bind(wx.EVT_MOUSEWHEEL, self._on_wheel)

    # never the keyboard focus: typing stays in the editor
    def AcceptsFocus(self) -> bool:
        return False

    def AcceptsFocusFromKeyboard(self) -> bool:
        return False

    def reset_fonts(self) -> None:
        self._fonts.clear()

    def _font(self, style: int) -> wx.Font:
        font = self._fonts.get(style)
        if font is None:
            view = self.ctl.view
            size = max(2, view.StyleGetSize(style) + view.GetZoom())
            info = (
                wx.FontInfo(size)
                .FaceName(view.StyleGetFaceName(style))
                .Bold(view.StyleGetBold(style))
                .Italic(view.StyleGetItalic(style))
                .Underlined(view.StyleGetUnderline(style))
            )
            font = self._fonts[style] = wx.Font(info)
        return font

    # -- mouse ----------------------------------------------------------------------------
    def _on_left_down(self, evt: wx.MouseEvent) -> None:
        row = evt.GetY() // max(1, self.line_height)
        if 0 <= row < len(self.rows):
            self.ctl.activate(row)

    def _on_wheel(self, evt: wx.MouseEvent) -> None:
        # the editor handles it (scrolling, Ctrl+wheel zoom) as if the pointer were over it
        view = self.ctl.view
        evt.SetEventObject(view)
        view.GetEventHandler().ProcessEvent(evt)

    # -- painting -------------------------------------------------------------------------
    def _on_paint(self, evt: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        self.draw(dc)

    def draw(self, dc: wx.DC) -> None:
        view = self.ctl.view
        width, height = self.GetClientSize()
        lh = self.line_height
        default = stc.STC_STYLE_DEFAULT
        bg = view.StyleGetBackground(default)
        dc.SetBackground(wx.Brush(bg))
        dc.Clear()
        widths = [view.GetMarginWidth(i) for i in range(styling.MARGIN_COUNT)]
        text_x = sum(widths) + view.GetMarginLeft()
        number = stc.STC_STYLE_LINENUMBER
        # the margins: the gutter colour, the fold margin in its own (as the editor)
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(view.StyleGetBackground(number)))
        dc.DrawRectangle(0, 0, min(text_x, width), height)
        theme = view._theme  # pyright: ignore[reportPrivateUsage]
        fold_w = widths[styling.MARGIN_FOLD]
        if theme is not None and fold_w:
            fold_x = sum(widths[: styling.MARGIN_FOLD])
            dc.SetBrush(
                wx.Brush(styling.colour(theme.color("fold_margin", theme.color("background"))))
            )
            dc.DrawRectangle(fold_x, 0, fold_w, height)
        num_x = sum(widths[: styling.MARGIN_NUMBERS])
        num_w = widths[styling.MARGIN_NUMBERS]
        x_offset = view.GetXOffset()
        tab = max(1, view.TextWidth(default, " ") * max(1, view.GetTabWidth()))
        for index, (line, text, styles) in enumerate(self.rows):
            top = index * lh
            if num_w:
                label = str(line + 1)
                dc.SetFont(self._font(number))
                dc.SetTextForeground(view.StyleGetForeground(number))
                label_w = view.TextWidth(number, label)
                dc.DrawText(label, num_x + max(0, num_w - label_w - 3), top)
            dc.SetClippingRegion(text_x, top, max(0, width - text_x), lh)
            x = text_x - x_offset
            for style, run in _runs(text, styles):
                if x >= width:
                    break
                pieces = run.split("\t")
                for k, piece in enumerate(pieces):
                    if k:  # a tab: to the next tab stop
                        x = text_x - x_offset + ((x - (text_x - x_offset)) // tab + 1) * tab
                    if not piece:
                        continue
                    w = view.TextWidth(style, piece)
                    if x + w > 0:
                        style_bg = view.StyleGetBackground(style)
                        if style_bg != bg:
                            dc.SetBrush(wx.Brush(style_bg))
                            dc.DrawRectangle(x, top, w, lh)
                        dc.SetFont(self._font(style))
                        dc.SetTextForeground(view.StyleGetForeground(style))
                        dc.DrawText(piece, x, top)
                    x += w
            dc.DestroyClippingRegion()
        if theme is not None:
            fg = theme.color("foreground")
            border = styling.colour(theme.color("popup_border", theme.color("indent_guide", fg)))
            dc.SetPen(wx.Pen(border))
            dc.DrawLine(0, height - 1, width, height - 1)


def _runs(text: bytes, styles: bytes) -> list[tuple[int, str]]:
    """``(style, text)`` runs of one line (consecutive bytes of the same style)."""
    runs: list[tuple[int, str]] = []
    start = 0
    for i in range(1, len(text) + 1):
        if i == len(text) or styles[i] != styles[start]:
            runs.append((styles[start], text[start:i].decode("utf-8", "replace")))
            start = i
    return runs


class StickyScroll:
    """The sticky scroll state of one view: which lines are pinned and their panel."""

    def __init__(self, view: EditorView) -> None:
        self.view = view
        self.max_lines = core.DEFAULT_MAX_LINES
        self.panel: StickyPanel | None = None
        self.lines: list[int] = []  # pinned document lines, outermost first
        self._busy = False
        self._texts: list[bytes] = []  # the pinned lines' text as last drawn (cheap scroll key)

    # -- configuration --------------------------------------------------------------------
    def configure(self, max_lines: int) -> None:
        """Settings / theme / zoom / syntax changed: forget the cached fonts and look again."""
        self.max_lines = max_lines
        if self.panel is not None:
            self.panel.reset_fonts()
        self.refresh(force=True)

    def dispose(self) -> None:
        """Feature switched off, or the view is going: remove the panel."""
        panel, self.panel, self.lines = self.panel, None, []
        if panel:
            parent = panel.GetParent()
            if not (parent and parent.IsBeingDeleted()):  # a parent being deleted does it
                panel.Destroy()

    # -- geometry (view moved / resized / shown) ------------------------------------------
    def relayout(self) -> None:
        panel = self.panel
        if panel is None or not self.lines:
            return
        view = self.view
        width = view.GetClientSize().width
        pos = view.GetPosition()
        panel.SetSize(pos.x, pos.y, width, len(self.lines) * panel.line_height + 1)
        panel.Raise()

    def on_view_shown(self, shown: bool) -> None:
        panel = self.panel
        if panel is not None:
            panel.Show(shown and bool(self.lines))
            if shown:
                self.relayout()

    # -- the hot path ---------------------------------------------------------------------
    def on_update_ui(self, updated: int) -> None:
        """``EVT_STC_UPDATEUI`` of the view (only called while the feature is on).

        * scroll / content: look at the pinned lines again - ``GetFirstVisibleLine`` + the
          fold walk (a few Scintilla calls per scope level; none when the top line is the
          document's first and nothing is pinned); the panel is rebuilt and repainted only
          when the pinned lines or their text changed;
        * horizontal scroll: a repaint of the panel (only when it is shown);
        * caret moved / content changed: with lines pinned, three Scintilla calls to see
          whether the caret ended up under the panel (then it is scrolled out from under).
        """
        if self._busy:
            return
        if updated & (stc.STC_UPDATE_V_SCROLL | stc.STC_UPDATE_CONTENT):
            self.refresh(content=bool(updated & stc.STC_UPDATE_CONTENT))
        if updated & stc.STC_UPDATE_H_SCROLL and self.lines and self.panel is not None:
            self.panel.Refresh()
        if self.lines and updated & (stc.STC_UPDATE_SELECTION | stc.STC_UPDATE_CONTENT):
            self._clear_caret()

    def refresh(self, *, force: bool = False, content: bool = True) -> None:
        """Recompute the pinned lines; update the panel when they (or their text) changed.

        ``content=False`` (a pure scroll: the document did not change, so neither did the
        styles of the lines) compares the pinned lines and their text first and builds the
        styled rows - one ``GetStyleAt`` per byte - only when those differ."""
        view = self.view
        first = view.GetFirstVisibleLine()
        top = view.DocLineFromVisible(first)
        if top <= 0 and not self.lines and not force:
            return  # nothing encloses the first line, and nothing was pinned
        lines = self._pinned(first, top) if top > 0 else []
        if not lines and not self.lines and self.panel is None:
            return
        panel = self.panel
        same = lines == self.lines and panel is not None and not force
        if same and not content and [self._text(n) for n in lines] == self._texts:
            return
        rows = [self._row(line) for line in lines]
        if same and rows == panel.rows:  # type: ignore[union-attr]
            return
        self._texts = [r[1] for r in rows]
        self.lines = lines
        if not lines:
            if panel is not None:
                panel.rows = []
                panel.Hide()
            return
        if panel is None:
            panel = self.panel = StickyPanel(view.GetParent(), self)
        panel.rows = rows
        panel.line_height = max(1, view.TextHeight(0))
        self.relayout()
        panel.Show(view.IsShown())
        panel.Refresh()

    def _pinned(self, first: int, top: int) -> list[int]:
        view = self.view
        # fold levels above the top line are valid once styled; a jump far down the file
        # (scroll bar, Goto Line) arrives before the paint that would style up to there
        count = view.GetLineCount()
        end_line = min(view.DocLineFromVisible(first + self.max_lines + 1), count - 1)
        end = view.PositionFromLine(end_line + 1)
        styled = view.GetEndStyled()
        if styled < end:
            view.Colourise(styled, end)
        return core.pinned_headers(
            line_under=lambda n: min(view.DocLineFromVisible(first + n), count - 1),
            fold_parent=view.GetFoldParent,
            last_child=lambda line: view.GetLastChild(line, -1),
            is_blank=self._is_blank,
            max_lines=self.max_lines,
            opener=self._opener,
        )

    def _is_blank(self, line: int) -> bool:
        view = self.view
        return view.GetLineIndentPosition(line) >= view.GetLineEndPosition(line)

    def _is_closer(self, line: int) -> bool:
        view = self.view
        return view.GetCharAt(view.GetLineIndentPosition(line)) in (0x29, 0x5D)  # ")" "]"

    def _opener(self, line: int) -> int:
        """The line shown for header ``line``: ``def f(`` rather than its ``) -> None:``."""
        return core.statement_start(
            line,
            indent=self.view.GetLineIndentation,
            is_blank=self._is_blank,
            is_closer=self._is_closer,
        )

    def _text(self, line: int) -> bytes:
        view = self.view
        start = view.PositionFromLine(line)
        end = min(view.GetLineEndPosition(line), start + MAX_LINE_BYTES + 1)  # +1: see clip_utf8
        # not GetStyledText: on wxGTK it hands back bytes of a buffer that is already freed
        return core.clip_utf8(bytes(view.GetTextRangeRaw(start, end)), MAX_LINE_BYTES)

    def _row(self, line: int) -> Row:
        view = self.view
        start = view.PositionFromLine(line)
        text = self._text(line)
        styles = bytes(view.GetStyleAt(start + i) & 0xFF for i in range(len(text)))
        return line, text, styles

    # -- interaction ----------------------------------------------------------------------
    def activate(self, row: int) -> None:
        """A click on pinned row ``row``: the caret goes to that header, which is scrolled
        to the top, right under the panel's rows of the scopes around it."""
        view = self.view
        line = self.lines[row]
        parents = core.enclosing_headers(
            line,
            fold_parent=view.GetFoldParent,
            last_child=lambda h: view.GetLastChild(h, -1),
            is_blank=self._is_blank,
            limit=self.max_lines,
            opener=self._opener,
        )
        self._busy = True
        try:
            view.GotoPos(view.GetLineIndentPosition(line))
            view.SetFirstVisibleLine(max(0, view.VisibleFromDocLine(line) - len(parents)))
        finally:
            self._busy = False
        self.refresh()
        view.SetFocus()

    def _clear_caret(self) -> None:
        """The caret must not hide behind the panel (Page Up, Find Next, Goto Line, an arrow
        key at the top put it in the first rows): scroll up until it is the first row under
        it. Only ever for a *caret move*, never for a wheel scroll, which is the user's."""
        view = self.view
        caret = view.VisibleFromDocLine(view.LineFromPosition(view.GetCurrentPos()))
        first = view.GetFirstVisibleLine()
        if not 0 <= caret - first < len(self.lines):
            return
        self._busy = True
        try:
            for _ in range(_CARET_ROUNDS):
                view.SetFirstVisibleLine(max(0, caret - len(self.lines)))
                self.refresh()
                first = view.GetFirstVisibleLine()
                if caret - first >= len(self.lines) or first == 0:
                    break
        finally:
            self._busy = False
