"""Saves the pane layout shortly after it changes (ARCHITECTURE §11).

AUI has no single "layout changed" event (docking, floating, moving a floating window and
dragging a sash all change it), so a light timer compares ``SavePerspective()`` strings and
saves once a change has been stable for one tick:

* project open → the project's session (``WorkspaceManager.save_async``),
* no project → the global default layout file (``AppPaths.default_layout``), which also
  seeds projects without their own layout.

The frame also saves on project switch / close / exit (session save, ``save_now``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import wx

from untitled3000.core.jsonstore import atomic_write_text

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

TICK_MS = 1000


def read_layout(path: Path) -> str | None:
    """The saved global default layout, or None (first run / unreadable)."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


class LayoutKeeper:
    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self._saved: str | None = None  # last layout written (or loaded) for this workspace
        self._candidate: str | None = None
        self._stopped = False  # the window is closing: never start the timer again
        self._timer = wx.Timer(frame)
        frame.Bind(wx.EVT_TIMER, self._on_tick, self._timer)
        self._timer.Start(TICK_MS)
        # a layout only changes while the user works in this window: no ticks while it is in
        # the background (the first tick after re-activation catches a change made just before)
        frame.Bind(wx.EVT_ACTIVATE, self._on_activate)

    def _on_activate(self, evt: wx.ActivateEvent) -> None:
        evt.Skip()
        frame = self.frame
        # (de)activation also arrives while the window is being closed / destroyed: a timer
        # started then would fire on a deleted window (a crash)
        if (
            self._stopped
            or not frame
            or frame.IsBeingDeleted()
            or getattr(frame, "_closing", False)
        ):
            return
        if evt.GetActive():
            if not self._timer.IsRunning():
                self._timer.Start(TICK_MS)
        elif self._timer.IsRunning():
            self._timer.Stop()

    def baseline(self) -> None:
        """The current layout counts as saved (just loaded / restored / switched)."""
        self._saved = self.frame.panes.save()
        self._candidate = None

    def _on_tick(self, _evt: wx.TimerEvent) -> None:
        frame = self.frame
        if not frame or frame.IsIconized() or getattr(frame, "_closing", False):
            return
        current = frame.panes.save()
        if current == self._saved:
            self._candidate = None
            return
        if current != self._candidate:
            self._candidate = current  # wait one more tick: the user may still be dragging
            return
        self._saved = current
        self._candidate = None
        if frame.project_root is None:
            self.write_global_default(current)
        else:
            frame.workspace.save_async()

    def write_global_default(self, layout: str | None = None, *, sync: bool = False) -> None:
        frame = self.frame
        layout = layout if layout is not None else frame.panes.save()
        frame.panes.global_default = layout
        path = frame.app.paths.default_layout

        def write() -> None:
            try:
                atomic_write_text(path, layout + "\n")
            except OSError as e:
                log.warning("could not save the default pane layout: %s", e)

        if sync or not frame.app.runtime.running:
            write()
        else:
            frame.app.runtime.run_blocking(write)

    def save_now(self) -> None:
        """Window closing: the no-project layout goes to the global default right away."""
        if self.frame.project_root is None:
            self.write_global_default(sync=True)

    def stop(self) -> None:
        self._stopped = True
        self._timer.Stop()
