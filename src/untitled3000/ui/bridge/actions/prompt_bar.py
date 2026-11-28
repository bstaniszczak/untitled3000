"""The prompt box: a strip at the bottom of the editor area (like the find panel) where a
question for Claude Code is typed.

One line of context ("Ask Claude Code about the method `Shape.area` — shapes/geometry.py:
12-30 → Claude Code in terminal 1") above the input. **Enter** sends, **Escape** cancels,
**Up / Down** walk the history. The input keeps its keys (:meth:`PromptInput.owns_key`):
typing, Enter / Escape / arrows and the usual text shortcuts (Ctrl+A, Ctrl+C …) never reach
the editor's key map.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import wx

from untitled3000.ui.bridge.actions.model import PromptHistory
from untitled3000.ui.editor.styling import colour

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme

#: Ctrl shortcuts that edit the input text instead of running the editor's command.
TEXT_CTRL_KEYS = frozenset(
    {
        "ctrl+a",
        "ctrl+c",
        "ctrl+v",
        "ctrl+x",
        "ctrl+z",
        "ctrl+y",
        "ctrl+insert",
        "ctrl+left",
        "ctrl+right",
        "ctrl+shift+left",
        "ctrl+shift+right",
        "ctrl+backspace",
        "ctrl+delete",
        "ctrl+home",
        "ctrl+end",
        "ctrl+shift+home",
        "ctrl+shift+end",
        "shift+insert",
        "shift+delete",
    }
)


def input_owns_key(key: str) -> bool:
    """Keys the prompt input handles itself: everything without Ctrl / Alt except F1-F24
    (typing, Enter, Escape, arrows, Home / End …), plus :data:`TEXT_CTRL_KEYS`."""
    if key == "+":
        mods, main = [], "+"
    elif key.endswith("++"):  # "ctrl++"
        mods, main = key[:-2].split("+"), "+"
    else:
        *mods, main = key.split("+")
    if set(mods) <= {"shift"}:
        return not (len(main) > 1 and main[0] == "f" and main[1:].isdigit())
    return key in TEXT_CTRL_KEYS


class PromptInput(wx.TextCtrl):
    def owns_key(self, key: str) -> bool:  # asked by MainFrame._on_char_hook
        return input_owns_key(key)


class PromptBar(wx.Panel):
    """Hidden until :meth:`open`. ``on_submit(text)`` returns True when the prompt went out
    (the bar closes) or False (it stays open with the text, e.g. Claude Code refused)."""

    def __init__(self, parent: wx.Window, theme: Theme, *, history: PromptHistory) -> None:
        super().__init__(parent)
        self.history = history
        self._on_submit: Callable[[str], bool] | None = None
        self._return_focus: wx.Window | None = None
        self.title = wx.StaticText(self, label="Claude")
        self.title.SetFont(self.title.GetFont().Bold())
        self.info = wx.StaticText(self, label="", style=wx.ST_ELLIPSIZE_END | wx.ST_NO_AUTORESIZE)
        self.input = PromptInput(self, style=wx.TE_PROCESS_ENTER)
        self.input.SetHint("Ask Claude Code… (Enter sends, Esc cancels, Up / Down: history)")
        self.btn_send = wx.Button(self, label="Send", style=wx.BU_EXACTFIT)
        self.btn_send.SetToolTip("Send to Claude Code (Enter)")
        btn_close = wx.Button(self, label="✕", size=(28, -1), style=wx.BU_EXACTFIT)
        btn_close.SetToolTip("Cancel (Escape)")

        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(self.title, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        top.Add(self.info, 1, wx.ALIGN_CENTER_VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.input, 1, wx.EXPAND)
        row.Add(self.btn_send, 0, wx.LEFT, 4)
        row.Add(btn_close, 0, wx.LEFT, 2)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(top, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        outer.Add(row, 0, wx.EXPAND | wx.ALL, 6)
        self.SetSizer(outer)
        self.apply_theme(theme)

        self.input.Bind(wx.EVT_KEY_DOWN, self._on_key)
        self.btn_send.Bind(wx.EVT_BUTTON, lambda e: self.submit())
        btn_close.Bind(wx.EVT_BUTTON, lambda e: self.close())

    def apply_theme(self, theme: Theme) -> None:
        bg = colour(theme.color("chrome_background", theme.color("background")))
        fg = colour(theme.color("chrome_foreground", theme.color("foreground")))
        self.SetBackgroundColour(bg)
        for t in (self.title, self.info):
            t.SetForegroundColour(fg)
        self.input.SetBackgroundColour(colour(theme.color("background")))
        self.input.SetForegroundColour(colour(theme.color("foreground")))
        self.Refresh()

    # -- open / close -----------------------------------------------------------------------
    def open(
        self,
        info: str,
        text: str,
        on_submit: Callable[[str], bool],
        *,
        return_focus: wx.Window | None = None,
    ) -> None:
        """Show the bar with ``info`` above the input, prefilled with ``text`` (caret at
        the end). Closing it while it has the focus gives the focus to ``return_focus``."""
        self._on_submit = on_submit
        self._return_focus = return_focus
        self.history.reset()
        self.set_info(info)
        self.input.ChangeValue(text)
        self.Show()
        self.GetParent().Layout()
        self.input.SetFocus()
        self.input.SetInsertionPointEnd()

    def set_info(self, text: str, *, error: bool = False) -> None:
        self.info.SetLabel(("⚠ " if error else "") + text)
        self.info.SetToolTip(text)

    def has_focus(self) -> bool:
        focus = wx.Window.FindFocus()
        while focus is not None:
            if focus is self:
                return True
            focus = focus.GetParent()
        return False

    def close(self) -> None:
        if not self.IsShown():
            return
        had_focus = self.has_focus()  # not when sending moved it to the terminal
        self.Hide()
        self.GetParent().Layout()
        self._on_submit = None
        back, self._return_focus = self._return_focus, None
        if had_focus and back:
            back.SetFocus()

    # -- actions ----------------------------------------------------------------------------
    def submit(self) -> None:
        text = self.input.GetValue().strip()
        if not text or self._on_submit is None:
            return
        self.history.add(text)
        if self._on_submit(text):
            self.close()

    def _set_text(self, text: str | None) -> None:
        if text is None:
            return
        self.input.ChangeValue(text)
        self.input.SetInsertionPointEnd()

    def _on_key(self, evt: wx.KeyEvent) -> None:
        code = evt.GetKeyCode()
        plain = not (evt.ControlDown() or evt.AltDown() or evt.ShiftDown())
        if code == wx.WXK_ESCAPE:
            self.close()
        elif code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.submit()
        elif code in (wx.WXK_UP, wx.WXK_NUMPAD_UP) and plain:
            self._set_text(self.history.older(self.input.GetValue()))
        elif code in (wx.WXK_DOWN, wx.WXK_NUMPAD_DOWN) and plain:
            self._set_text(self.history.newer())
        else:
            evt.Skip()
