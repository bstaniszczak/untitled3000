"""MicroPython REPL pane (dockable AUI pane ``repl``): a small terminal on the board.

Header: connection state ("Connected: MicroPython 1.24.0 — Raspberry Pi Pico on COM5"),
Connect / Disconnect / Reconnect, Stop (Ctrl+C), Soft Reset (Ctrl+D), Clear. Below it a
read-only :class:`ReplView` (Scintilla) that renders the :class:`~.terminal.Terminal`
model and sends keystrokes raw to the board:

* typing, Enter, Backspace, Delete, arrows (board-side history), Home / End, Tab
  (board-side completion), Ctrl+D (soft reset), Ctrl+E (paste mode), Ctrl+U, unbound
  Ctrl+letters → the board;
* Ctrl+C copies when text is selected, else interrupts (KeyboardInterrupt / stops a run /
  cancels a file operation); Ctrl+Shift+C / Ctrl+Insert copy; Ctrl+V / Ctrl+Shift+V /
  Shift+Insert paste (several lines → paste mode, very long text → run with raw-paste);
  Ctrl+A selects all; Ctrl+L clears the pane;
* everything else (Ctrl+P, Ctrl+Shift+P, Ctrl+S, Ctrl+Tab, F-keys, Ctrl+K chords, Escape
  → back to the editor) stays a global shortcut — :meth:`ReplView.owns_key` tells the
  frame's key hook which keys to leave alone.

Traceback lines (``File "main.py", line 12``) are links: click (or double-click the line)
→ the local file at that line (``<stdin>`` = the file that was run).

The model is kept even before the pane is first shown; the controls are created on
first show (startup budget).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import wx
import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.deferred import post_alive
from untitled3000.ui.editor import styling
from untitled3000.ui.fonts import mono_face
from untitled3000.ui.keys import key_from_event
from untitled3000.ui.micropython import model
from untitled3000.ui.micropython.terminal import Damage, Terminal

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.micropython.bridge import DeviceBridge

# Styles of the REPL document (its own document: no clash with the editor registry)
STYLE_OUT = 0
STYLE_ERR = 1
STYLE_INFO = 2
STYLE_LINK = 3
_STREAM_STYLE = {"repl": STYLE_OUT, "stdout": STYLE_OUT, "stderr": STYLE_ERR}
_LOCAL_SELECT_KEYS = {
    "shift+left",
    "shift+right",
    "shift+up",
    "shift+down",
    "shift+home",
    "shift+end",
    "pageup",
    "pagedown",
    "shift+pageup",
    "shift+pagedown",
}


@dataclass
class _Run:
    """Terminal rows (absolute) printed by one run, and the file that was run."""

    start: int
    end: int | None
    path: Path | None


class ReplView(stc.StyledTextCtrl):
    """The terminal view. Read-only for Scintilla; keys go to the board."""

    def __init__(self, parent: wx.Window, pane: ReplPane) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.pane = pane
        self.SetMarginWidth(0, 0)
        self.SetMarginWidth(1, 0)
        self.SetMarginWidth(2, 0)
        self.SetWrapMode(stc.STC_WRAP_CHAR)
        self.SetUndoCollection(False)
        self.SetReadOnly(True)
        self.UsePopUp(stc.STC_POPUP_NEVER)
        self.SetCaretWidth(2)
        self.SetLexer(stc.STC_LEX_CONTAINER)
        self.Bind(wx.EVT_KEY_DOWN, self._on_key_down)
        self.Bind(wx.EVT_CHAR, self._on_char)
        self.Bind(stc.EVT_STC_HOTSPOT_CLICK, self._on_hotspot)
        self.Bind(wx.EVT_LEFT_DCLICK, self._on_dclick)
        self.Bind(wx.EVT_CONTEXT_MENU, self._on_menu)
        self.Bind(stc.EVT_STC_STYLENEEDED, lambda e: None)

    # -- key routing (MainFrame._on_char_hook asks first) ---------------------------------
    def owns_key(self, key: str) -> bool:
        return model.repl_owns_key(key)

    @property
    def bridge(self) -> DeviceBridge:
        return self.pane.frame.micropython

    def handle_key(self, key: str) -> bool:
        """Act on a named key (``"enter"``, ``"ctrl+c"`` …). False: not ours (let the
        character event / Scintilla have it)."""
        if key == "ctrl+c":
            if self.has_selection():
                self.Copy()
            else:
                self.bridge.interrupt()
            return True
        if key in ("ctrl+shift+c", "ctrl+insert"):
            self.Copy()
            return True
        if key in ("ctrl+v", "ctrl+shift+v", "shift+insert"):
            self.paste()
            return True
        if key == "ctrl+a":
            self.SelectAll()
            return True
        if key == "ctrl+l":
            self.pane.clear()
            return True
        data = model.KEY_BYTES.get(key)
        if data is not None:
            self.bridge.repl_send(data)
            return True
        return False

    def type_text(self, text: str) -> None:
        """Characters typed by the user (EVT_CHAR, tests)."""
        if text:
            self.bridge.repl_send(text)

    def paste(self, text: str | None = None) -> None:
        if text is None:
            text = _clipboard_text()
        if text:
            self.bridge.paste(text)

    def has_selection(self) -> bool:
        a, b = self.GetSelection()
        return a != b

    def _on_key_down(self, evt: wx.KeyEvent) -> None:
        key = key_from_event(evt)
        if key is None:
            evt.Skip()  # modifier / AltGr character → EVT_CHAR
            return
        if key in _LOCAL_SELECT_KEYS:
            evt.Skip()  # selection / scrolling in the pane
            return
        if self.handle_key(key):
            return
        evt.Skip()  # → EVT_CHAR

    def _on_char(self, evt: wx.KeyEvent) -> None:
        code = evt.GetUnicodeKey()
        if code == wx.WXK_NONE:
            code = evt.GetKeyCode()
        if code >= 32 and code != 127:
            self.type_text(chr(code))
        elif 1 < code < 32 and code not in (8, 9, 10, 13, 27):
            self.bridge.repl_send(bytes([code]))  # unbound Ctrl+letter (Ctrl+B, Ctrl+F …)

    # -- mouse ------------------------------------------------------------------------------
    def _on_hotspot(self, evt: stc.StyledTextEvent) -> None:
        line = self.LineFromPosition(evt.GetPosition())
        post_alive(self.pane.frame.app.dispatcher, self, self.pane.open_link, line)

    def _on_dclick(self, evt: wx.MouseEvent) -> None:
        line = self.LineFromPosition(self.PositionFromPoint(evt.GetPosition()))
        if not self.pane.open_link(line):
            evt.Skip()

    def _on_menu(self, evt: wx.ContextMenuEvent) -> None:
        menu = wx.Menu()
        entries = [
            ("Copy\tCtrl+C", self.Copy, self.has_selection()),
            ("Paste\tCtrl+V", self.paste, True),
            ("Select All\tCtrl+A", self.SelectAll, True),
            ("Clear\tCtrl+L", self.pane.clear, True),
            None,
            ("Interrupt (Ctrl+C)", self.bridge.interrupt, self.bridge.connected),
            ("Soft Reset (Ctrl+D)", self.bridge.soft_reset, self.bridge.connected),
        ]
        with wx.LogNull():
            for e in entries:
                if e is None:
                    menu.AppendSeparator()
                    continue
                label, fn, enabled = e
                item = menu.Append(wx.ID_ANY, label)
                item.Enable(enabled)
                menu.Bind(wx.EVT_MENU, lambda _e, f=fn: f(), item)
        self.PopupMenu(menu)
        menu.Destroy()

    # -- rendering --------------------------------------------------------------------------
    def _display_lines(self) -> int:
        last = self.GetLineCount() - 1
        return self.VisibleFromDocLine(last) + max(1, self.WrapCount(last))

    def at_bottom(self) -> bool:
        return self.GetFirstVisibleLine() + self.LinesOnScreen() >= self._display_lines() - 1

    def render(self, term: Terminal, dmg: Damage | None) -> None:
        """Apply ``dmg`` (None = everything) from ``term`` to the document."""
        follow = self.at_bottom()
        self.SetReadOnly(False)
        try:
            if dmg is None:
                self.ClearAll()
                first = 0
            else:
                if dmg.trimmed:
                    end = self.PositionFromLine(min(dmg.trimmed, self.GetLineCount()))
                    if end > 0:
                        self.DeleteRange(0, end)
                first = dmg.first_row
            n = len(term.lines)
            if first < n:
                start = self.PositionFromLine(first)
                if start < 0:
                    start = self.GetLength()
                self.SetTargetRange(start, self.GetLength())
                self.ReplaceTarget("\n".join(term.lines[first:]))
                pos = start
                for r in range(first, n):
                    pos = self._style_line(pos, term.lines[r], term.attrs[r]) + 1
        finally:
            self.SetReadOnly(True)
        row, col = term.cursor
        if not self.has_selection():
            line = term.lines[row]
            p = self.PositionFromLine(row) + len(line[:col].encode("utf-8"))
            self.SetEmptySelection(p)
        if follow:
            self.SetFirstVisibleLine(max(0, self._display_lines() - self.LinesOnScreen()))

    def _style_line(self, pos: int, text: str, attrs: str) -> int:
        """Style one line starting at byte ``pos``; returns the byte position of its end."""
        if not text:
            return pos
        self.StartStyling(pos)
        ascii_ = text.isascii()
        i, n = 0, len(text)
        while i < n:
            a = attrs[i] if i < len(attrs) else "\x00"
            j = i + 1
            while j < n and (attrs[j] if j < len(attrs) else "\x00") == a:
                j += 1
            seg = text[i:j]
            self.SetStyling(len(seg) if ascii_ else len(seg.encode("utf-8")), ord(a))
            i = j
        end = pos + (n if ascii_ else len(text.encode("utf-8")))
        from untitled3000.core.mpy_traceback import FRAME_RE  # lazy: startup budget

        m = FRAME_RE.match(text) if "File " in text else None
        if m is not None:
            k = len(text) - len(text.lstrip())
            off = k if ascii_ else len(text[:k].encode("utf-8"))
            self.StartStyling(pos + off)
            self.SetStyling(end - pos - off, STYLE_LINK)
        return end

    def apply_theme(self, theme: Theme, face: str, size: int) -> None:
        styling.apply_base_style(self, theme, face, size)
        self.SetLexer(stc.STC_LEX_CONTAINER)
        fg = theme.color("foreground")
        self.StyleSetForeground(
            STYLE_ERR, styling.colour(theme.color("diagnostic_error", "#f14c4c"))
        )
        self.StyleSetForeground(STYLE_INFO, styling.colour(theme.color("palette_hint", fg)))
        self.StyleSetItalic(STYLE_INFO, True)
        self.StyleSetForeground(STYLE_LINK, styling.colour(theme.color("palette_match", fg)))
        self.StyleSetUnderline(STYLE_LINK, True)
        self.StyleSetHotSpot(STYLE_LINK, True)
        self.SetHotspotActiveUnderline(True)
        self.SetCaretLineVisible(False)
        self.SetMarginWidth(0, 0)
        self.SetMarginWidth(1, 0)
        self.SetMarginWidth(2, 0)
        self.SetMarginWidth(3, 0)


def _clipboard_text() -> str:
    text = ""
    cb = wx.TheClipboard
    if cb.Open():
        try:
            data = wx.TextDataObject()
            if cb.GetData(data):
                text = data.GetText()
        finally:
            cb.Close()
    return text


class ReplPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        self.frame = frame
        self.term = Terminal(
            int(frame.app.settings.get("micropython.repl_max_lines", 5000) or 5000)
        )
        self.view: ReplView | None = None
        self._built = False
        self._theme: Theme | None = None
        self._header = ("Not connected", "disconnected", False)
        self.runs: list[_Run] = []

    @property
    def bridge(self) -> DeviceBridge:
        return self.frame.micropython

    # -- building ---------------------------------------------------------------------------
    def ensure_built(self) -> None:
        if self._built:
            return
        self._built = True
        self.Freeze()
        self.label = wx.StaticText(self, label="", style=wx.ST_ELLIPSIZE_END)
        self.buttons: dict[str, wx.Button] = {}
        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(self.label, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 6)
        for name, label, tip in (
            (
                "connect",
                "Connect",
                "Connect to the board (micropython.port; click the status bar to pick a port)",
            ),
            ("stop", "Stop", "Ctrl+C: stop the running program / file"),
            ("reset", "Soft Reset", "Ctrl+D: restart the interpreter (runs boot.py / main.py)"),
            ("clear", "Clear", "Clear the pane (Ctrl+L)"),
        ):
            b = wx.Button(self, label=label, style=wx.BU_EXACTFIT)
            b.SetToolTip(tip)
            b.Bind(wx.EVT_BUTTON, lambda e, n=name: self._on_button(n))
            self.buttons[name] = b
            top.Add(b, 0, wx.LEFT, 2)
        self.view = ReplView(self, self)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(top, 0, wx.EXPAND | wx.ALL, 2)
        s.Add(self.view, 1, wx.EXPAND)
        self.SetSizer(s)
        if self._theme is not None:
            self.apply_theme(self._theme)
        else:
            self.apply_theme(self.frame.app.theme)
        self.view.render(self.term, None)
        self._show_header()
        self.Layout()
        self.Thaw()

    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        if not self._built or self.view is None:
            return
        bg = styling.colour(theme.color("chrome_background", theme.color("background")))
        fg = styling.colour(theme.color("chrome_foreground", theme.color("foreground")))
        self.SetBackgroundColour(bg)
        self.label.SetBackgroundColour(bg)
        self.label.SetForegroundColour(fg)
        settings = self.frame.app.settings
        face = mono_face(str(settings.get("editor.font_face", "Consolas")))
        size = int(settings.get("editor.font_size", 11))
        self.view.apply_theme(theme, face, size)
        self.view.render(self.term, None)

    def focus(self) -> None:
        self.ensure_built()
        if self.view is not None:
            self.view.SetFocus()

    # -- header -----------------------------------------------------------------------------
    def set_header(self, text: str, state: str, *, lost: bool = False) -> None:
        h = (text, state, lost)
        if h == self._header:
            return
        self._header = h
        self._show_header()

    def _show_header(self) -> None:
        if not self._built:
            return
        text, state, lost = self._header
        icon = {"connected": "⚡", "connecting": "⟳", "resetting": "⟳"}.get(
            state, "⚠" if lost else "○"
        )
        self.label.SetLabel(f"{icon} {text}")
        self.label.SetToolTip(text)
        b = self.buttons["connect"]
        if state in ("connected", "resetting") or self.bridge.reconnecting:
            b.SetLabel("Disconnect")
        else:
            b.SetLabel("Reconnect" if lost else "Connect")
        live = state == "connected"
        self.buttons["stop"].Enable(live)
        self.buttons["reset"].Enable(live)
        self.Layout()

    def _on_button(self, name: str) -> None:
        br = self.bridge
        if name == "connect":
            if br.connected or br.reconnecting:
                br.disconnect()
            elif br.lost:
                br.reconnect()
            else:
                br.connect()
        elif name == "stop":
            br.interrupt()
        elif name == "reset":
            br.soft_reset()
        elif name == "clear":
            self.clear()

    # -- output -----------------------------------------------------------------------------
    def _apply(self, dmg: Damage) -> None:
        if self._built and self.view is not None:
            self.view.render(self.term, dmg)

    def write(self, text: str, stream: str = "repl") -> None:
        self._apply(self.term.feed(text, _STREAM_STYLE.get(stream, STYLE_OUT)))

    def info(self, text: str) -> None:
        """A line from the editor itself (connect / disconnect …), on a line of its own."""
        prefix = "" if self.term.at_line_start() else "\r\n"
        self._apply(self.term.feed(f"{prefix}— {text}\r\n", STYLE_INFO))

    def clear(self) -> None:
        self._apply(self.term.clear())

    def set_max_lines(self, n: int) -> None:
        self.term.set_max_lines(n)

    # -- runs and links ---------------------------------------------------------------------
    def begin_run(self, path: Path | None, name: str) -> None:
        self.info(f"run {name}")
        self.runs.append(_Run(self.term.row + self.term.trimmed_total, None, path))
        del self.runs[:-50]

    def end_run(self) -> None:
        if self.runs and self.runs[-1].end is None:
            self.runs[-1].end = self.term.row + self.term.trimmed_total

    def stdin_path_at(self, row: int) -> Path | None:
        """The file run when terminal row ``row`` was printed (``<stdin>`` frames)."""
        absolute = row + self.term.trimmed_total
        for run in reversed(self.runs):
            if run.start <= absolute and (run.end is None or absolute <= run.end):
                return run.path
        return None

    def open_link(self, row: int) -> bool:
        """Open the traceback frame on terminal row ``row``; False if it is not one."""
        if not 0 <= row < len(self.term.lines):
            return False
        from untitled3000.core.mpy_traceback import parse_frame_line

        found = parse_frame_line(self.term.lines[row])
        if found is None:
            return False
        file, line, _func = found
        self.bridge.open_frame(file, line, self.stdin_path_at(row))
        return True
