"""Ctrl+click on code: go to the definition (``editor.ctrl_click``).

* ``"definition"`` (default): Ctrl+click moves the caret to the clicked place and runs
  *Go to Definition* (``lsp.goto_definition``: the language server, the plugins' providers
  and the built-in lookup, ``core/definitions``); while Ctrl is held the name under the
  mouse is underlined and the pointer becomes a hand, like a link. Ctrl+Alt+click adds a
  caret instead (what plain Ctrl+click does in Scintilla).
* ``"add_caret"``: Scintilla's own behaviour (Ctrl+click adds a caret), no underline.

The view keeps one :class:`CtrlClick`; the window sets :attr:`EditorView.on_goto_definition`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import wx
import wx.stc as stc

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView

LINK_INDICATOR = 15  # container indicators: 9 find, 10-14 diagnostics, 16-23 plugins
_NAME_CHARS = re.compile(r"[\w$\-]")


def ctrl_click_mode(view: EditorView) -> str:
    mode = str(view.setting("editor.ctrl_click", "definition") or "definition")
    return mode if mode in ("definition", "add_caret") else "definition"


def _plain_ctrl(evt: wx.MouseEvent | wx.KeyEvent) -> bool:
    """Ctrl (Cmd on macOS) without Alt / Shift."""
    return bool(evt.CmdDown() and not evt.AltDown() and not evt.ShiftDown())


class CtrlClick:
    def __init__(self, view: EditorView) -> None:
        self.view = view
        self._shown: tuple[int, int] | None = None  # the underlined byte range
        self._defined = False
        view.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        view.Bind(wx.EVT_MOTION, self._on_motion)
        view.Bind(wx.EVT_KEY_DOWN, self._on_key)
        view.Bind(wx.EVT_KEY_UP, self._on_key)
        view.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)

    def define(self, colour: wx.Colour | None = None) -> None:
        """(Re)define the underline (after a theme change)."""
        ed = self.view
        ed.IndicatorSetStyle(LINK_INDICATOR, stc.STC_INDIC_PLAIN)
        ed.IndicatorSetForeground(
            LINK_INDICATOR, colour or ed.StyleGetForeground(stc.STC_STYLE_DEFAULT)
        )
        ed.IndicatorSetUnder(LINK_INDICATOR, False)
        self._defined = True

    # -- clicks -----------------------------------------------------------------------------
    def _active(self) -> bool:
        return ctrl_click_mode(self.view) == "definition"

    def _on_left_down(self, evt: wx.MouseEvent) -> None:
        if not self._active() or not evt.CmdDown() or evt.ShiftDown():
            evt.Skip()
            return
        view = self.view
        pos = view.PositionFromPointClose(evt.GetX(), evt.GetY())
        if pos == stc.STC_INVALID_POSITION:
            evt.Skip()  # the margin, past the end of a line: Scintilla's click
            return
        if evt.AltDown():  # Ctrl+Alt+click: another caret
            view.SetFocus()
            view.AddSelection(pos, pos)
            return
        self.clear()
        view.SetFocus()
        view.SetEmptySelection(pos)
        cb = view.on_goto_definition
        if cb is not None:
            cb(view)  # the lookup answers later (a server, a worker thread): nothing blocks

    # -- the underline while Ctrl is held ---------------------------------------------------
    def _on_motion(self, evt: wx.MouseEvent) -> None:
        if self._active() and _plain_ctrl(evt) and not evt.LeftIsDown():
            # not passed on: Scintilla would put its own pointer back on every move
            self._underline_at(evt.GetPosition())
            return
        evt.Skip()
        if self._shown is not None:
            self.clear()

    def _on_key(self, evt: wx.KeyEvent) -> None:
        evt.Skip()
        if evt.GetKeyCode() not in (wx.WXK_CONTROL, wx.WXK_RAW_CONTROL, wx.WXK_COMMAND):
            if self._shown is not None:
                self.clear()
            return
        if evt.GetEventType() == wx.wxEVT_KEY_DOWN and self._active() and _plain_ctrl(evt):
            pt = self.view.ScreenToClient(wx.GetMousePosition())
            if self.view.GetClientRect().Contains(pt):
                self._underline_at(pt)
        else:
            self.clear()

    def _on_leave(self, evt: wx.MouseEvent) -> None:
        evt.Skip()
        self.clear()

    def _underline_at(self, pt: wx.Point) -> None:
        view = self.view
        pos = view.PositionFromPointClose(pt.x, pt.y)
        word = self._word_at(pos) if pos != stc.STC_INVALID_POSITION else None
        if word == self._shown:
            return
        self.clear()
        if word is None:
            return
        if not self._defined:
            self.define()
        a, b = word
        view.SetIndicatorCurrent(LINK_INDICATOR)
        view.IndicatorFillRange(a, b - a)
        view.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        self._shown = word

    def _word_at(self, pos: int) -> tuple[int, int] | None:
        """Byte range of the name around ``pos`` (letters, digits, ``_``, ``$``, ``-``)."""
        view = self.view
        line = view.LineFromPosition(pos)
        start = view.PositionFromLine(line)
        text = view.GetLineText(line) if hasattr(view, "GetLineText") else view.GetLine(line)
        raw = text.encode("utf-8")
        col = pos - start
        if col < 0 or col > len(raw):
            return None
        chars = raw.decode("utf-8", "replace")
        ci = len(raw[:col].decode("utf-8", "ignore"))
        if ci >= len(chars) or not _NAME_CHARS.match(chars[ci]):
            return None
        a = ci
        while a > 0 and _NAME_CHARS.match(chars[a - 1]):
            a -= 1
        b = ci
        while b < len(chars) and _NAME_CHARS.match(chars[b]):
            b += 1
        if not chars[a:b].strip("-$"):
            return None
        ba = start + len(chars[:a].encode("utf-8"))
        bb = start + len(chars[:b].encode("utf-8"))
        return ba, bb

    def clear(self) -> None:
        if self._shown is None:
            return
        view = self.view
        if view:
            a, b = self._shown
            view.SetIndicatorCurrent(LINK_INDICATOR)
            view.IndicatorClearRange(a, b - a)
            view.SetCursor(wx.Cursor(wx.CURSOR_IBEAM))
        self._shown = None
