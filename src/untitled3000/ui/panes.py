"""Dockable / floating side panes on top of ``wx.aui.AuiManager``.

Every side panel (file tree, minimap, find results; later outline, problems, git, terminal)
is a named AUI pane: dockable left / right / bottom, detachable as a floating window,
hideable, and stackable as tabs with other panes on the same side. Pane names are stable
identifiers — perspectives refer to them.

Layouts (ARCHITECTURE §11) are AUI perspective strings — docking, sizes, tab stacks,
visibility and floating windows' position / size:

* per project in the project's session (``WorkspaceManager``),
* the **global default** (``AppPaths.default_layout``) saved from the no-project window; it
  seeds projects without their own layout (``load(None)``),
* the **built-in** layout (``remember_default``) seeds the global default itself.

``load`` pulls floating windows that would open off-screen (monitor gone) back onto the
primary display (``core.screen.fit_on_screen``).

Panes that come and go while the window lives (a plugin's web pane — ``ui/plugins/web.py``)
keep their place: :meth:`PaneManager.remove` and :meth:`PaneManager.load` remember the
perspective part of a pane that is not there, :meth:`PaneManager.save` writes it back into
the layout, :meth:`PaneManager.add` applies it (``core/pane_layout.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

import wx
import wx.aui as aui

from untitled3000.core.pane_layout import pane_parts, part_shown, with_parts
from untitled3000.core.screen import Rect, fit_on_screen
from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour

log = logging.getLogger(__name__)

Dock = Literal["left", "right", "bottom"]


@dataclass(frozen=True)
class PaneSpec:
    name: str  # stable id used in perspectives and commands (view.toggle_<name>)
    title: str
    dock: Dock
    size: tuple[int, int]  # best size (width for left/right, height for bottom)
    visible: bool = True
    caption: bool = True
    position: int = 0  # order within the dock column/row (Files 0, Outline 1 below it)
    layer: int = 0  # 0 = next to the editor; higher layers are further out (debug panes: 1)
    row: int = 0  # rows of one dock side; higher rows are closer to the editor


class PaneManager:
    def __init__(self, frame: wx.Frame, center: wx.Window) -> None:
        self.closed = False  # uninit() ran: the frame is going
        self.mgr = aui.AuiManager(
            frame,
            aui.AUI_MGR_ALLOW_FLOATING
            | aui.AUI_MGR_TRANSPARENT_HINT
            | aui.AUI_MGR_HINT_FADE
            | aui.AUI_MGR_NO_VENETIAN_BLINDS_FADE
            | aui.AUI_MGR_LIVE_RESIZE,
        )
        self.specs: dict[str, PaneSpec] = {}
        self.mgr.AddPane(center, aui.AuiPaneInfo().Name("editor").CenterPane().PaneBorder(False))
        self._default_perspective: str | None = None  # built-in
        self.global_default: str | None = None  # user's default (no-project window)
        # pane name -> its part of a perspective, for panes that come and go (a plugin's web
        # pane) while they are absent: put back into every saved layout, applied on add
        self._absent: dict[str, str] = {}
        self.update()

    def add(self, spec: PaneSpec, window: wx.Window, *, update: bool = True) -> None:
        """Register a pane; ``update=False`` when adding several (then call :meth:`update`).
        A pane removed earlier (:meth:`remove`) or named in a layout loaded while it was
        absent comes back where it was."""
        info = (
            aui.AuiPaneInfo()
            .Name(spec.name)
            .Caption(spec.title)
            .BestSize(*spec.size)
            .MinSize(60, 40)
            .FloatingSize(*_float_size(spec))
            .CloseButton(True)
            .MaximizeButton(False)
            .PinButton(False)
            .CaptionVisible(spec.caption)
            .Floatable(True)
            .Dockable(True)
            .Show(spec.visible)
            .DestroyOnClose(False)
        )
        {"left": info.Left, "right": info.Right, "bottom": info.Bottom}[spec.dock]()
        info.Layer(spec.layer).Row(spec.row).Position(spec.position)
        saved = self._absent.pop(spec.name, None)
        if saved is not None:
            try:
                self.mgr.LoadPaneInfo(saved, info)
            except Exception:
                log.exception("could not restore the layout of pane %s", spec.name)
            info.Name(spec.name).Caption(spec.title)
        self.specs[spec.name] = spec
        self.mgr.AddPane(window, info)
        if update:
            self.update()

    def remove(self, name: str, *, update: bool = True) -> wx.Window | None:
        """Stop managing pane ``name`` (the caller destroys its window, returned); its place
        is remembered for a later :meth:`add` and kept in saved layouts meanwhile."""
        p = self.pane(name)
        self.specs.pop(name, None)
        if not p.IsOk():
            return None
        window = p.window
        self._absent[name] = self.mgr.SavePaneInfo(p)
        self.mgr.DetachPane(window)
        if update:
            self.update()
        return window

    def pane(self, name: str) -> aui.AuiPaneInfo:
        return self.mgr.GetPane(name)

    def absent_shown(self, name: str) -> bool:
        """Pane ``name`` is not there (yet), but the loaded layout shows it (a plugin's
        declared pane before the plugin runs)."""
        part = self._absent.get(name)
        return part is not None and bool(part_shown(part))

    def is_shown(self, name: str) -> bool:
        p = self.pane(name)
        return p.IsOk() and p.IsShown()

    def show(self, name: str, show: bool = True) -> None:
        p = self.pane(name)
        if p.IsOk() and p.IsShown() != show:
            p.Show(show)
            self.update()

    def toggle(self, name: str) -> None:
        self.show(name, not self.is_shown(name))

    # -- perspectives ----------------------------------------------------------------------
    def remember_default(self) -> None:
        """Snapshot of the initial layout: the built-in default."""
        self._default_perspective = self.mgr.SavePerspective()

    @property
    def builtin_default(self) -> str | None:
        return self._default_perspective

    def default(self) -> str | None:
        """Layout for a project without its own: the global default, else built-in."""
        return self.global_default or self._default_perspective

    def save(self) -> str:
        """The layout as a perspective string, absent panes' parts included."""
        return with_parts(self.mgr.SavePerspective(), self._absent)

    def load(self, perspective: str | None) -> None:
        """Apply a saved perspective (missing → the default layout). Panes in it that do not
        exist (yet) are remembered for :meth:`add`; panes added after it was saved keep their
        default placement."""
        text = perspective or self.default()
        if not text:
            return
        # this layout's places for the absent panes (another project's are not carried over)
        self._absent = {n: p for n, p in pane_parts(text).items() if not self.pane(n).IsOk()}
        try:
            self.mgr.LoadPerspective(text, True)
        except Exception:
            log.exception("could not load pane layout")
        # never lose the editor area
        self.mgr.GetPane("editor").Show()
        self.keep_floating_on_screen(update=False)
        self.update()

    def keep_floating_on_screen(self, *, update: bool = True) -> list[str]:
        """Move floating panes whose title bar is on no connected monitor onto the primary
        display. Returns the names of the panes that moved."""
        areas: list[Rect] = []
        primary = 0
        for i in range(wx.Display.GetCount()):
            d = wx.Display(i)
            a = d.GetClientArea()
            areas.append((a.x, a.y, a.width, a.height))
            if d.IsPrimary():
                primary = i
        moved: list[str] = []
        panes = self.mgr.GetAllPanes()
        for p in panes:
            if not p.IsFloating():
                continue
            pos, size = p.floating_pos, p.floating_size
            w = size.width if size.width > 0 else 300
            h = size.height if size.height > 0 else 300
            rect = (pos.x, pos.y, w, h)
            if pos.x == -1 and pos.y == -1:  # wx default: placed by AUI itself
                continue
            fixed = fit_on_screen(rect, areas, primary)
            if fixed != rect:
                p.FloatingPosition(wx.Point(fixed[0], fixed[1]))
                p.FloatingSize(wx.Size(fixed[2], fixed[3]))
                moved.append(p.name)
        if moved:
            log.info("floating panes moved back on screen: %s", ", ".join(moved))
            if update:
                self.update()
        return moved

    # -- theme ------------------------------------------------------------------------------
    def apply_theme(self, theme: Theme) -> None:
        art = self.mgr.GetArtProvider()
        bg = colour(theme.color("chrome_background", theme.color("background")))
        fg = colour(theme.color("chrome_foreground", theme.color("foreground")))
        active = colour(theme.color("tab_active_background", theme.color("background")))
        for key, c in (
            (aui.AUI_DOCKART_BACKGROUND_COLOUR, bg),
            (aui.AUI_DOCKART_SASH_COLOUR, bg),
            (aui.AUI_DOCKART_BORDER_COLOUR, bg),
            (aui.AUI_DOCKART_GRIPPER_COLOUR, bg),
            (aui.AUI_DOCKART_INACTIVE_CAPTION_COLOUR, bg),
            (aui.AUI_DOCKART_INACTIVE_CAPTION_GRADIENT_COLOUR, bg),
            (aui.AUI_DOCKART_INACTIVE_CAPTION_TEXT_COLOUR, fg),
            (aui.AUI_DOCKART_ACTIVE_CAPTION_COLOUR, active),
            (aui.AUI_DOCKART_ACTIVE_CAPTION_GRADIENT_COLOUR, active),
            (aui.AUI_DOCKART_ACTIVE_CAPTION_TEXT_COLOUR, fg),
        ):
            art.SetColour(key, c)
        art.SetMetric(aui.AUI_DOCKART_SASH_SIZE, 4)
        art.SetMetric(aui.AUI_DOCKART_PANE_BORDER_SIZE, 0)
        art.SetMetric(aui.AUI_DOCKART_GRADIENT_TYPE, aui.AUI_GRADIENT_NONE)
        self.update()

    def uninit(self) -> None:
        self.closed = True
        self.mgr.UnInit()

    def update(self) -> None:
        """``mgr.Update()``, but not once the frame is closing: a late answer (a code review
        operation that finished after the window began closing) showed a pane on an
        uninitialised manager and crashed (macOS, in wxAuiManager::Update)."""
        if not self.closed:
            self.mgr.Update()


def _float_size(spec: PaneSpec) -> tuple[int, int]:
    w, h = spec.size
    return (max(w, 240), 500) if spec.dock in ("left", "right") else (700, max(h, 200))
