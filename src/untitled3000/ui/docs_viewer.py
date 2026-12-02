"""Documentation viewer: one notebook tab that shows `docs/` rendered (never editable).

The docs open as a preview only; links between pages navigate
*inside this tab*; ← / → (and Alt+Left / Alt+Right) go back and forward like a browser.
The page is not an ``EditorPage`` (not saved in the session, nothing to edit).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import wx

from untitled3000.core.keymap import key_label
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.preview import MarkdownPreview

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame


class DocsPage(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        self.frame = frame
        self.current: tuple[Path, str] | None = None
        self.shown_text: str | None = None  # Markdown shown in place of the file (What's new)
        self._back: list[tuple[Path, str]] = []
        self._forward: list[tuple[Path, str]] = []

        bar = wx.Panel(self)
        self.back_btn = wx.Button(bar, label="←", style=wx.BU_EXACTFIT)
        self.fwd_btn = wx.Button(bar, label="→", style=wx.BU_EXACTFIT)
        self.back_btn.SetToolTip(f"Back ({key_label('alt+left')})")
        self.fwd_btn.SetToolTip(f"Forward ({key_label('alt+right')})")
        self.title = wx.StaticText(bar, label="")
        self.back_btn.Bind(wx.EVT_BUTTON, lambda e: self.go_back())
        self.fwd_btn.Bind(wx.EVT_BUTTON, lambda e: self.go_forward())
        bs = wx.BoxSizer(wx.HORIZONTAL)
        bs.Add(self.back_btn, 0, wx.ALL, 3)
        bs.Add(self.fwd_btn, 0, wx.TOP | wx.BOTTOM | wx.RIGHT, 3)
        bs.Add(self.title, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        bar.SetSizer(bs)
        self.bar = bar

        self.preview = MarkdownPreview(self, frame)
        self.preview.on_markdown_link = self.navigate
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(bar, 0, wx.EXPAND)
        s.Add(self.preview, 1, wx.EXPAND)
        self.SetSizer(s)
        self.apply_theme()
        self._update()

    def apply_theme(self) -> None:
        t = self.frame.app.theme
        bg = colour(t.color("chrome_background", t.color("background")))
        fg = colour(t.color("chrome_foreground", t.color("foreground")))
        for w in (self, self.bar, self.title):
            w.SetBackgroundColour(bg)
            w.SetForegroundColour(fg)
        self.preview.apply_theme(t)

    # -- navigation -------------------------------------------------------------------------
    def navigate(
        self, path: Path, fragment: str = "", *, remember: bool = True, text: str | None = None
    ) -> None:
        """Show ``path`` (``text``: this Markdown in its place, not kept in the history —
        Back / Forward show the file itself)."""
        if self.current is not None and remember:
            if self.current[0] == path and fragment and text is None:
                self.preview.scroll_to_fragment(fragment)
                return
            self._back.append(self.current)
            self._forward.clear()
        self.current = (path, fragment)
        self.shown_text = text
        self.preview.show_file(path, fragment, text=text)
        self._update()
        self.back_btn.SetFocus()  # keys stay with us (WebView2 is another process)

    def adopt_history(self, other: DocsPage) -> None:
        """Show what ``other`` shows, with its Back / Forward history (the tab moved to
        another window: a web view is re-created, never moved)."""
        self._back = list(other._back)
        self._forward = list(other._forward)
        if other.current is not None:
            path, fragment = other.current
            self.navigate(path, fragment, remember=False, text=other.shown_text)
        else:
            self._update()

    def go_back(self) -> None:
        if self._back and self.current is not None:
            self._forward.append(self.current)
            path, frag = self._back.pop()
            self.navigate(path, frag, remember=False)

    def go_forward(self) -> None:
        if self._forward and self.current is not None:
            self._back.append(self.current)
            path, frag = self._forward.pop()
            self.navigate(path, frag, remember=False)

    def _update(self) -> None:
        self.back_btn.Enable(bool(self._back))
        self.fwd_btn.Enable(bool(self._forward))
        name = self.current[0].stem.replace("-", " ") if self.current else ""
        self.title.SetLabel(name)
        area = self.frame.areas.of_page(self)  # any editor area
        if area is not None and name:
            area.notebook.SetPageText(area.notebook.GetPageIndex(self), f"Docs: {name}")
        self.bar.Layout()
