"""Floating editor windows: a top-level frame owned by the main window with its own tabs.

A :class:`FloatingWindow` shows one editor area (``ui/editor_area.py``): its own
``EditorTabs`` (tab groups, splits, the same tab bar as the main window) and its own status
bar. Everything else belongs to the main window (``MainFrame``): the commands and the key
map (keys typed here go through the main window's resolver once), the panes, the language
server / git / debugger / review bridges. ``MainFrame.create_floating_window`` creates,
registers and shows one; ``MainFrame.close_floating_window`` takes it down (by default its
tabs go back to the main window first, without any question: nothing is lost).

Closing the window (its close button, Alt+F4) moves its tabs back to the main window. A
floating window that has had tabs closes by itself once its last tab leaves (closed, or
moved to another window).

macOS: the window has no menu bar of its own; the main window's menu bar stays shown while
it is active (``wx.MenuBar.MacSetCommonMenuBar``, set by ``ui/menus.py``) and its commands
are forwarded to the main window. See ``docs/dev/floating-windows.md``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import wx

from untitled3000.core.screen import Rect, fit_on_screen
from untitled3000.ui.editor.page import EditorPage
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.editor_area import EditorArea
from untitled3000.ui.status_bar import SB_LSP, StatusBarController
from untitled3000.ui.tabs import EditorTabs

if TYPE_CHECKING:
    from untitled3000.core.disposable import Disposable
    from untitled3000.core.theme import Theme
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

#: size of a new floating window (DIP) and the offset of a new one from the window it
#: comes from (cascading)
DEFAULT_SIZE = (900, 650)
CASCADE = 40


def displays() -> tuple[list[Rect], int]:
    """The client areas of the connected displays and the primary display's index."""
    areas: list[Rect] = []
    primary = 0
    for i in range(wx.Display.GetCount()):
        d = wx.Display(i)
        a = d.GetClientArea()
        areas.append((a.x, a.y, a.width, a.height))
        if d.IsPrimary():
            primary = i
    return areas, primary


def default_rect(near: wx.TopLevelWindow, size: tuple[int, int] | None = None) -> Rect:
    """A new window's rectangle: cascaded from ``near`` (the window the tab comes from),
    at most as large as it."""
    if size is None:
        dip = near.FromDIP(wx.Size(*DEFAULT_SIZE))
        size = (dip.width, dip.height)
    w, h = size
    r = near.GetScreenRect()
    if r.width > 0 and r.height > 0:
        w, h = min(w, r.width), min(h, r.height)
    step = near.FromDIP(CASCADE)
    return (r.x + step, r.y + step, max(1, w), max(1, h))


def place(rect: Rect) -> Rect:
    """``rect`` kept reachable on the displays connected now (``core/screen.fit_on_screen``:
    unchanged when its title bar can be grabbed, else moved onto the primary display)."""
    areas, primary = displays()
    return fit_on_screen(rect, areas, primary)


def present(win: wx.TopLevelWindow, *, activate: bool = True) -> None:
    """Show a new floating window: in front and active, or (``activate`` False: a session
    restore) without taking the focus. The GUI tests replace this: their windows stay
    off-screen and never take the focus."""
    if activate:
        win.Show()
        win.Raise()
    else:
        win.ShowWithoutActivating()


class FloatingWindow(wx.Frame):
    """A floating editor window of ``frame`` (see the module doc). Create it through
    ``MainFrame.create_floating_window``."""

    def __init__(self, frame: MainFrame, window_id: int, rect: Rect) -> None:
        x, y, w, h = rect
        super().__init__(
            frame,
            title=frame.GetTitle(),
            pos=wx.Point(x, y),
            size=wx.Size(w, h),
            style=wx.DEFAULT_FRAME_STYLE,
        )
        self.frame = frame
        self.window_id = window_id
        self.closing = False  # close_floating_window is taking it down
        self.had_tabs = False  # closes by itself once its last tab leaves (not before)
        icons = frame.GetIcons()
        if not icons.IsEmpty():
            self.SetIcons(icons)
        # the editor area + the find panel's slot (the find panel moves into the window
        # it is opened in: MainFrame.dock_find_panel)
        self.panel = wx.Panel(self)
        self.notebook = EditorTabs(self.panel, frame.app.dispatcher)
        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.sizer.Add(self.notebook, 1, wx.EXPAND)
        self.panel.SetSizer(self.sizer)
        self.area = EditorArea(frame, self, self.notebook, window_id=window_id)
        self.area.status = StatusBarController(frame, self.area)
        self.area.status.apply_widths()
        self.seed_status()
        self._theme: Disposable | None = frame.ext.on_theme(self.apply_theme)
        self.apply_theme(frame.app.theme)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_SHOW, self._on_show)
        self.Bind(wx.EVT_ACTIVATE, self._on_activate)
        if wx.Platform == "__WXMAC__":
            # the main window's menu bar is shown while this window is active: its items
            # run the main window's commands (in the context of the active area: this one)
            self.Bind(wx.EVT_MENU, frame.menus.on_menu)
            self.Bind(wx.EVT_MENU_OPEN, frame.menus.on_menu_open)

    def __repr__(self) -> str:
        return f"<FloatingWindow {self.window_id}>"

    # -- status bar -----------------------------------------------------------------------
    def seed_status(self) -> None:
        """The LSP / git / review fields as the main window's bar shows them now (the
        frame writes them to every bar only when they change)."""
        main = self.frame.status_ctl
        bar = self.area.status
        bar.set_lsp(main.bar.GetStatusText(SB_LSP))
        bar.review_text = main.review_text
        bar.set_git(main.git_text)

    # -- theme ----------------------------------------------------------------------------
    def apply_theme(self, theme: Theme) -> None:
        if not self:
            return
        self.notebook.apply_theme(theme)
        bg = colour(theme.color("chrome_background", theme.color("background")))
        for w in (self, self.panel):
            w.SetBackgroundColour(bg)
        self.Refresh()

    # -- title ----------------------------------------------------------------------------
    def update_title(self) -> None:
        """The title follows this window's current tab (like the main window's)."""
        from untitled3000.core.project import window_title

        frame = self.frame
        page = self.area.active_page()
        if isinstance(page, EditorPage):
            view = page.view
            where = str(view.buffer.path) if view.buffer.path else view.buffer.display_name
            title = window_title(frame.project_root, where, dirty=view.dirty)
        elif page is not None:
            nb = self.notebook
            text = nb.GetPageText(nb.GetPageIndex(page))
            title = window_title(frame.project_root, text or None)
        else:
            title = window_title(frame.project_root)
        if self.GetTitle() != title:
            self.SetTitle(title)

    def _on_show(self, evt: wx.ShowEvent) -> None:
        """Shown again (a parked project resumed): what changed while it was hidden."""
        evt.Skip()
        if evt.IsShown() and not self.closing and self.frame:
            self.seed_status()
            self.update_title()

    def _on_activate(self, evt: wx.ActivateEvent) -> None:
        evt.Skip()  # the main window's handler (add_area) runs too
        if evt.GetActive() and not self.closing and self.frame:
            self.update_title()

    # -- closing --------------------------------------------------------------------------
    def _on_close(self, evt: wx.CloseEvent) -> None:
        """The close button / Alt+F4: the tabs go back to the main window (no questions)."""
        if self.closing:
            evt.Skip()
            return
        self.frame.close_floating_window(self)

    def release(self) -> None:
        """Before the window is destroyed: what it borrowed from the main window goes back
        (the find panel), the theme subscription ends."""
        if self._theme is not None:
            self._theme.dispose()
            self._theme = None
        frame = self.frame
        panel = frame.find_panel if frame else None
        if panel and panel.GetParent() is self.panel:
            if panel.IsShown():
                panel.close()  # its highlights go; it opens again where it is asked for
            frame.dock_find_panel(frame.areas.main)

    def Destroy(self) -> bool:
        self.release()
        return super().Destroy()
