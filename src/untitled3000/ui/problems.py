"""Problems pane: every diagnostic of the project (dockable AUI pane ``problems``).

A virtual list over ``core.diagnostics.DiagnosticStore`` (filled by the LSP bridge) plus
the app-wide *extra* stores (:meth:`ProblemsPane.add_store`: the settings problems, the
plugins' diagnostics — an untitled tab's are listed under its title):
severity, message, source/code, file and line. Severity toggles filter it, "current file"
limits it to the active tab. Enter / double-click opens the location; F8 / Shift+F8 walk
the problems in the editor (``lsp.next_problem`` / ``lsp.prev_problem``).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import wx

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.diagnostics import DiagnosticStore, ProblemRow, Severity
from untitled3000.core.disposable import Disposable
from untitled3000.core.textpos import Pos
from untitled3000.core.theme import Theme
from untitled3000.core.uris import uri_key
from untitled3000.ui.editor.decorations import severity_colour
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.lsp.bridge import UNTITLED

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

_GLYPH = {
    Severity.ERROR: "✕",
    Severity.WARNING: "⚠",
    Severity.INFORMATION: "i",
    Severity.HINT: "·",
}
_COLUMNS = (("", 26), ("Message", 460), ("Source", 120), ("File", 220), ("Line", 70))
REFRESH_DELAY = 0.15


@dataclass(frozen=True)
class PseudoSource:
    """Rows whose URI starts with ``prefix`` are not files (Code Review's failed operations):
    ``label`` is the "File" column, ``open`` activates the row."""

    prefix: str
    label: Callable[[ProblemRow], str]
    open: Callable[[ProblemRow], None]


class _List(wx.ListCtrl):
    def __init__(self, parent: wx.Window, pane: ProblemsPane) -> None:
        super().__init__(
            parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.LC_SINGLE_SEL | wx.BORDER_NONE
        )
        self.pane = pane
        for i, (title, width) in enumerate(_COLUMNS):
            self.InsertColumn(i, title, width=width)
        self._attrs: dict[int, wx.ItemAttr] = {}

    def set_theme(self, theme: Theme, bg: wx.Colour, fg: wx.Colour) -> None:
        self.SetBackgroundColour(bg)
        self.SetForegroundColour(fg)
        self._attrs = {}
        for sev in Severity:
            attr = wx.ItemAttr()
            attr.SetTextColour(fg)
            attr.SetBackgroundColour(bg)
            self._attrs[int(sev)] = attr
        self._glyph_colours = {int(s): colour(severity_colour(theme, int(s))) for s in Severity}

    def OnGetItemText(self, item: int, column: int) -> str:
        rows = self.pane.rows
        if not 0 <= item < len(rows):
            return ""
        r = rows[item]
        if column == 0:
            return _GLYPH.get(r.severity, "?")
        if column == 1:
            return r.message.replace("\r", " ").replace("\n", " ")
        if column == 2:
            return f"{r.source}({r.code})" if r.code else r.source
        if column == 3:
            return self.pane.display_path(r)
        return "" if self.pane.pseudo_for(r) is not None else str(r.line + 1)

    def OnGetItemAttr(self, item: int) -> wx.ItemAttr | None:  # pyright: ignore[reportIncompatibleMethodOverride]
        rows = self.pane.rows
        if not 0 <= item < len(rows):
            return None
        return self._attrs.get(int(rows[item].severity))


class ProblemsPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        self.frame = frame
        self.store: DiagnosticStore | None = None
        self.extra: list[DiagnosticStore] = []  # shown in every workspace (settings files)
        self._extra_subs: list[Disposable] = []
        self.pseudo: list[PseudoSource] = []
        self.rows: list[ProblemRow] = []
        self._sub: Disposable | None = None
        self._timer: Cancellable | None = None
        self.root: str | None = None  # project root for relative paths
        self._built = False  # controls are created when the pane is first shown (startup)
        self._theme: Theme | None = None

    def ensure_built(self) -> None:
        """Create the controls (first time the pane is shown) and fill them."""
        if self._built:
            return
        self._built = True
        self.Freeze()
        bar = wx.BoxSizer(wx.HORIZONTAL)
        self.toggles: dict[int, wx.ToggleButton] = {}
        for sev, label in (
            (Severity.ERROR, "Errors"),
            (Severity.WARNING, "Warnings"),
            (Severity.INFORMATION, "Info"),
            (Severity.HINT, "Hints"),
        ):
            b = wx.ToggleButton(self, label=label, style=wx.BU_EXACTFIT)
            b.SetValue(sev != Severity.HINT)
            b.Bind(wx.EVT_TOGGLEBUTTON, lambda e: self.refresh())
            self.toggles[int(sev)] = b
            bar.Add(b, 0, wx.RIGHT, 3)
        self.current_only = wx.CheckBox(self, label="Current file only")
        self.current_only.Bind(wx.EVT_CHECKBOX, lambda e: self.refresh())
        bar.Add(self.current_only, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        self.summary = wx.StaticText(self, label="")
        bar.AddStretchSpacer()
        bar.Add(self.summary, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.list = _List(self, self)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(bar, 0, wx.EXPAND | wx.ALL, 3)
        s.Add(self.list, 1, wx.EXPAND)
        self.SetSizer(s)
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda e: self.open_row(e.GetIndex()))
        if self._theme is not None:
            self.apply_theme(self._theme)
        self.Thaw()
        self.refresh()

    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        if not self._built:
            return
        bg = colour(theme.color("chrome_background", theme.color("background")))
        fg = colour(theme.color("chrome_foreground", theme.color("foreground")))
        for w in (self, self.summary, self.current_only):
            w.SetBackgroundColour(bg)
            w.SetForegroundColour(fg)
        self.list.set_theme(theme, colour(theme.color("background")), fg)
        self.list.Refresh()

    # -- data -------------------------------------------------------------------------------
    def set_store(self, store: DiagnosticStore | None, root: str | None = None) -> None:
        """Show ``store`` (the active workspace's diagnostics; ``None`` = nothing)."""
        if self._sub is not None:
            self._sub.dispose()
            self._sub = None
        self.store, self.root = store, root
        if store is not None:
            self._sub = store.subscribe(lambda uris: self._schedule())
        self.refresh()

    def add_store(self, store: DiagnosticStore) -> None:
        """Also list ``store``'s diagnostics, whatever the active workspace."""
        if any(s is store for s in self.extra):
            return
        self.extra.append(store)
        self._extra_subs.append(store.subscribe(lambda uris: self._schedule()))
        self._schedule()

    def remove_store(self, store: DiagnosticStore) -> None:
        """Stop listing ``store`` (a window closing must not stay subscribed to an app-wide
        store)."""
        for i, s in enumerate(self.extra):
            if s is store:
                del self.extra[i]
                self._extra_subs.pop(i).dispose()
                break
        if self:
            self._schedule()

    def add_pseudo(self, source: PseudoSource) -> None:
        """Rows with ``source.prefix`` URIs are shown and activated by ``source``."""
        self.pseudo = [p for p in self.pseudo if p.prefix != source.prefix] + [source]

    def pseudo_for(self, row: ProblemRow) -> PseudoSource | None:
        return next((p for p in self.pseudo if row.uri.startswith(p.prefix)), None)

    def stores(self) -> list[DiagnosticStore]:
        return ([self.store] if self.store is not None else []) + self.extra

    def _schedule(self) -> None:
        if self._timer is None:
            self._timer = self.frame.app.dispatcher.call_later(REFRESH_DELAY, self.refresh)

    def refresh(self) -> None:
        self._timer = None
        if not self or not self._built:
            return
        stores = self.stores()
        severities = {s for s, b in self.toggles.items() if b.GetValue()}
        rows = [r for store in stores for r in store.problems(severities)]
        if self.current_only.GetValue():
            key = self._active_key()
            rows = [r for r in rows if key is not None and uri_key(r.uri) == key]
        self.rows = rows
        counts = None
        for store in stores:
            counts = store.counts() if counts is None else counts + store.counts()
        for sev, b in self.toggles.items():
            n = 0
            if counts is not None:
                n = {1: counts.errors, 2: counts.warnings, 3: counts.infos, 4: counts.hints}[sev]
            base = b.GetLabel().split(" (")[0]
            b.SetLabel(f"{base} ({n})" if n else base)
        self.summary.SetLabel(f"{len(self.rows)} shown")
        self.Layout()
        self.list.SetItemCount(len(self.rows))
        self.list.Refresh()

    def _active_key(self) -> str | None:
        view = self.frame.active_view()
        if view is None:
            return None
        if view.buffer.path is None:
            return f"{UNTITLED}{view.buffer.id}"  # a plugin's diagnostics of an untitled tab
        from untitled3000.core.uris import path_to_uri

        return uri_key(path_to_uri(str(view.buffer.path)))

    def display_path(self, row: ProblemRow) -> str:
        pseudo = self.pseudo_for(row)
        if pseudo is not None:
            return pseudo.label(row)
        if row.uri.startswith(UNTITLED):
            view = self.frame.lsp.untitled_view(row.uri)
            return view.buffer.display_name if view is not None else row.uri
        path = row.path
        if self.root and path.lower().startswith(self.root.lower()):
            rel = path[len(self.root) :].lstrip("\\/")
            return rel or os.path.basename(path)
        return path

    # -- navigation -------------------------------------------------------------------------
    def open_row(self, index: int, *, focus: bool = True) -> None:
        if not 0 <= index < len(self.rows):
            return
        r = self.rows[index]
        d = r.diagnostic
        pseudo = self.pseudo_for(r)
        if pseudo is not None:
            pseudo.open(r)
            return
        if r.uri.startswith(UNTITLED):
            self.frame.lsp.open_uri(r.uri, d.range.start, d.range.end, focus=focus)
            return
        self.frame.open_at(r.path, d.range.start, d.range.end, focus=focus)

    def on_active_view_changed(self) -> None:
        if self._built and self.current_only.GetValue():
            self.refresh()


__all__ = ["Pos", "ProblemsPane"]
