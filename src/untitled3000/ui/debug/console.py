"""Debug Console pane (``debug_console``): program output and an evaluate prompt.

* Output by category in colours (stdout, **stderr** red, adapter / console messages grey,
  ``important`` highlighted); chunks are appended as they come (debugpy sends stderr nearly
  character by character). At most ``debug.console_max_lines`` lines are kept.
* The input line evaluates in the selected stack frame (``evaluate(context="repl")``:
  statements allowed); Up / Down browse the history, Tab completes (when the adapter
  supports ``completions``), Escape clears.
* Output that arrives before the pane was ever shown is buffered (same line cap).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.debug.model import History, coalesce_runs, lines_to_drop
from untitled3000.ui.editor.styling import apply_selection_colours, colour
from untitled3000.ui.fonts import mono_face

if TYPE_CHECKING:
    from untitled3000.ui.debug.bridge import DebugBridge

STDOUT, STDERR, CONSOLE, IMPORTANT, ECHO, RESULT, ERROR, INFO = range(8)
FLUSH_DELAY = 0.06  # s between console writes (about 16 Hz)
_CATEGORY = {"stdout": STDOUT, "stderr": STDERR, "console": CONSOLE, "important": IMPORTANT}
_COLOURS = {  # style → (theme key, default)
    STDERR: ("debug_console_stderr", "#f48771"),
    CONSOLE: ("debug_console_info", "#8b949e"),
    IMPORTANT: ("debug_console_important", "#cca700"),
    ECHO: ("debug_console_input", "#3794ff"),
    ERROR: ("debug_console_error", "#f14c4c"),
    INFO: ("debug_console_info", "#8b949e"),
}


class ConsolePane(wx.Panel):
    def __init__(self, parent: wx.Window, bridge: DebugBridge) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.built = False
        self._theme: Theme | None = None
        self._pending: list[tuple[str, int]] = []
        self._pending_lines = 0
        self._batch: list[tuple[str, int]] = []  # output waiting for the next flush
        self._flush_timer: Any = None
        self.history = History()
        self._completing: tuple[str, int] | None = None

    # -- building ---------------------------------------------------------------------------
    def ensure_built(self) -> None:
        if self.built:
            return
        self.built = True
        self.Freeze()
        out = self.out = stc.StyledTextCtrl(self, style=wx.BORDER_NONE)
        out.SetLexer(stc.STC_LEX_CONTAINER)
        out.SetReadOnly(True)
        out.SetUndoCollection(False)
        out.SetWrapMode(stc.STC_WRAP_WORD)
        out.SetMarginWidth(1, 0)
        out.SetMarginWidth(0, 0)
        out.SetCaretLineVisible(False)
        out.UsePopUp(stc.STC_POPUP_ALL)
        prompt = wx.StaticText(self, label=">")
        self.input = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER | wx.BORDER_SIMPLE)
        self.input.SetHint("Evaluate in the selected frame (Enter; ↑↓ history; Tab completes)")
        self.input.Bind(wx.EVT_TEXT_ENTER, lambda e: self.submit())
        self.input.Bind(wx.EVT_KEY_DOWN, self._on_key)
        clear = wx.Button(self, label="Clear", style=wx.BU_EXACTFIT)
        clear.SetToolTip("Clear the console")
        clear.Bind(wx.EVT_BUTTON, lambda e: self.clear())
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(prompt, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        row.Add(self.input, 1, wx.EXPAND)
        row.Add(clear, 0, wx.LEFT, 2)
        self.prompt = prompt
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(out, 1, wx.EXPAND)
        s.Add(row, 0, wx.EXPAND | wx.ALL, 2)
        self.SetSizer(s)
        if self._theme is not None:
            self._style(self._theme)
        self.Thaw()
        self.Layout()
        pending, self._pending = self._pending, []
        self._pending_lines = 0
        self._batch = [*pending, *self._batch]
        self.flush()

    def refresh(self) -> None:
        pass  # output is pushed; nothing to re-read

    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        if self.built:
            self._style(theme)

    def _style(self, theme: Theme) -> None:
        out = self.out
        settings = self.bridge.app.settings
        face = mono_face(str(settings.get("editor.font_face", "Consolas")))
        size = int(settings.get("editor.font_size", 11))
        bg = colour(theme.color("background"))
        fg = colour(theme.color("foreground"))
        out.StyleResetDefault()
        out.StyleSetFaceName(stc.STC_STYLE_DEFAULT, face)
        out.StyleSetSize(stc.STC_STYLE_DEFAULT, max(6, size - 1))
        out.StyleSetForeground(stc.STC_STYLE_DEFAULT, fg)
        out.StyleSetBackground(stc.STC_STYLE_DEFAULT, bg)
        out.StyleClearAll()
        for style, (key, default) in _COLOURS.items():
            out.StyleSetForeground(style, colour(theme.color(key, default)))
        out.StyleSetBold(IMPORTANT, True)
        out.StyleSetItalic(INFO, True)
        out.SetCaretForeground(fg)
        apply_selection_colours(out, theme)
        chrome = colour(theme.color("chrome_background", theme.color("background")))
        chrome_fg = colour(theme.color("chrome_foreground", theme.color("foreground")))
        self.SetBackgroundColour(chrome)
        self.prompt.SetForegroundColour(chrome_fg)
        self.prompt.SetBackgroundColour(chrome)
        self.Refresh()

    # -- output -----------------------------------------------------------------------------
    def max_lines(self) -> int:
        try:
            return int(self.bridge.setting("console_max_lines", 10000))
        except TypeError, ValueError:
            return 10000

    def output(self, category: str, text: str) -> None:
        self._write(text, _CATEGORY.get(category, STDOUT))

    def echo(self, expression: str) -> None:
        self._write(f"> {expression}\n", ECHO)

    def result(self, text: str) -> None:
        self._write(text, RESULT)

    def error(self, text: str) -> None:
        self._write(text, ERROR)

    def info(self, text: str) -> None:
        self._write(text, INFO)

    def begin(self, name: str) -> None:
        """A session starts: a separator line (the output of earlier runs stays)."""
        if self._last_char() not in ("", "\n"):
            self._write("\n", INFO)
        self._write(f"── {name} ──\n", INFO)

    def _write(self, text: str, style: int) -> None:
        if not text:
            return
        if not self.built:
            self._pending.append((text, style))
            self._pending_lines += text.count("\n")
            limit = self.max_lines()
            while self._pending and limit > 0 and self._pending_lines > limit + 200:
                old, _ = self._pending.pop(0)
                self._pending_lines -= old.count("\n")
            return
        # batched (10-20 Hz): a print loop is one GUI update per tick, not one per line
        self._batch.append((text, style))
        if self._flush_timer is None:
            self._flush_timer = self.bridge.app.dispatcher.call_later(FLUSH_DELAY, self.flush)

    def _last_char(self) -> str:
        """The last character shown or waiting ("" = nothing yet)."""
        for text, _ in reversed(self._batch if self.built else self._pending):
            if text:
                return text[-1]
        if not self.built or not self.out.GetLength():
            return ""
        return chr(self.out.GetCharAt(self.out.GetLength() - 1))

    def flush(self) -> None:
        """Write the output gathered since the last flush (one edit, one scroll)."""
        timer, self._flush_timer = self._flush_timer, None
        if timer is not None:
            timer.cancel()
        batch, self._batch = self._batch, []
        if not batch or not self.built:
            return
        out = self.out
        at_end = out.GetCurrentPos() >= out.GetLength() or out.GetLength() == 0
        last_visible = out.GetFirstVisibleLine() + out.LinesOnScreen() >= out.GetLineCount() - 1
        out.SetReadOnly(False)
        for text, style in coalesce_runs(batch):
            self._append(text, style)
        limit = self.max_lines()
        drop = lines_to_drop(out.GetLineCount() - 1, limit, max(100, limit // 10))
        if drop:
            out.DeleteRange(0, out.PositionFromLine(drop))
        out.SetReadOnly(True)
        if at_end or last_visible:
            out.GotoPos(out.GetLength())
            out.ScrollToEnd()

    def _append(self, text: str, style: int) -> None:
        out = self.out
        start = out.GetLength()
        out.AppendText(text)
        out.StartStyling(start)
        out.SetStyling(out.GetLength() - start, style)

    def text(self) -> str:
        """Everything shown (tests); includes output buffered before the pane was built."""
        if not self.built:
            return "".join(t for t, _ in self._pending)
        self.flush()
        return self.out.GetText()

    def clear(self) -> None:
        self._batch = []
        if not self.built:
            self._pending = []
            self._pending_lines = 0
            return
        self.out.SetReadOnly(False)
        self.out.ClearAll()
        self.out.SetReadOnly(True)

    # -- input ------------------------------------------------------------------------------
    def focus_input(self) -> None:
        self.ensure_built()
        self.input.SetFocus()

    def submit(self) -> None:
        text = self.input.GetValue()
        if not text.strip():
            return
        self.history.add(text)
        self.input.ChangeValue("")
        self.bridge.evaluate_console(text.strip())

    def _on_key(self, evt: wx.KeyEvent) -> None:
        code = evt.GetKeyCode()
        if code == wx.WXK_UP:
            value = self.history.prev(self.input.GetValue())
            if value is not None:
                self._set_input(value)
        elif code == wx.WXK_DOWN:
            value = self.history.next()
            if value is not None:
                self._set_input(value)
        elif code == wx.WXK_ESCAPE:
            self.input.ChangeValue("")
        elif code == wx.WXK_TAB and not evt.HasAnyModifiers():
            self.complete()
        else:
            evt.Skip()

    def _set_input(self, value: str) -> None:
        self.input.ChangeValue(value)
        self.input.SetInsertionPointEnd()

    def complete(self) -> None:
        """Tab: the adapter's completions at the caret (one → inserted, more → a menu)."""
        text = self.input.GetValue()
        caret = self.input.GetInsertionPoint()

        def got(items: list[Any]) -> None:
            if not self or self.input.GetValue() != text:
                return
            if not items:
                wx.Bell()
                return
            if len(items) == 1:
                self._apply_completion(text, caret, items[0])
                return
            menu = wx.Menu()
            for it in items[:40]:
                mi = menu.Append(wx.ID_ANY, it.label)
                menu.Bind(wx.EVT_MENU, lambda e, c=it: self._apply_completion(text, caret, c), mi)
            self.input.PopupMenu(menu)
            menu.Destroy()

        self.bridge.completions(text, caret, got)

    def _apply_completion(self, text: str, caret: int, item: Any) -> None:
        insert = item.text or item.label
        start = item.start if item.start is not None else _word_start(text, caret)
        length = item.length if item.length else caret - start
        new = text[:start] + insert + text[start + length :]
        self.input.ChangeValue(new)
        self.input.SetInsertionPoint(start + len(insert))
        self.input.SetFocus()


def _word_start(text: str, caret: int) -> int:
    i = caret
    while i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_"):
        i -= 1
    return i
