"""Candidate (c): one small shaped / layered top-level popup per effect.

Each live sprite = one borderless, no-taskbar, always-on-top ``wx.Frame`` of 24x24 px that is
moved with the sprite and shown WITHOUT activating (the editor keeps the keyboard focus). It
is shaped with the frame's bitmap (``SetShape``) so clicks outside the sprite pixels fall
through; ``--clickthrough`` (Windows) also sets WS_EX_TRANSPARENT | WS_EX_LAYERED |
WS_EX_NOACTIVATE so even the sprite pixels do not take the mouse. 32 windows max
(``MAX_LIVE``); they are pooled (hidden, not destroyed) so spawning creates no window.

Run: ``uv run python spikes/effects_overlay/c_popup.py --auto [--clickthrough]``
Look for: popups stealing focus, appearing in Alt-Tab / the taskbar, lagging behind the text
when the editor window moves, the tick ms with 30 windows, behaviour on a second monitor and
with the window maximised, Wayland (programs may not position top-level windows there!),
macOS Spaces / full screen.
"""

from __future__ import annotations

import argparse
import sys
import time

import wx
from common import MAX_LIVE, SPRITE, Harness


def extra(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--clickthrough", action="store_true")


class Pop(wx.Frame):
    def __init__(self, parent: wx.Window, h: Harness) -> None:
        style = (
            wx.FRAME_NO_TASKBAR
            | wx.STAY_ON_TOP
            | wx.FRAME_SHAPED
            | wx.BORDER_NONE
            | wx.FRAME_TOOL_WINDOW
        )
        super().__init__(parent, style=style, size=(SPRITE, SPRITE))
        self.h = h
        self.frame_no = -1
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self.on_paint)
        if sys.platform == "win32" and h.args.clickthrough:
            import ctypes

            u = ctypes.windll.user32
            hwnd = self.GetHandle()
            # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            u.SetWindowLongPtrW(
                hwnd, -20, u.GetWindowLongPtrW(hwnd, -20) | 0x80000 | 0x20 | 0x8000000
            )

    def _cell(self, n: int) -> wx.Bitmap:
        return self.h.sheet.GetSubBitmap(wx.Rect(n * SPRITE, 0, SPRITE, SPRITE))

    def on_paint(self, _e: wx.PaintEvent) -> None:
        dc = wx.PaintDC(self)
        dc.DrawBitmap(self._cell(max(self.frame_no, 0)), 0, 0, True)

    def show_frame(self, n: int, screen: wx.Point) -> None:
        self.Move(screen)
        if n != self.frame_no:
            self.frame_no = n
            self.SetShape(wx.Region(self._cell(n), wx.Colour(0, 0, 0, 0)))
            self.Refresh(False)
        if not self.IsShown():
            self.ShowWithoutActivating()


def main() -> None:
    h = Harness("c_popup", extra=extra)
    pool = [Pop(h.frame, h) for _ in range(MAX_LIVE)]

    def on_tick() -> None:
        now = time.perf_counter()
        live = h.fx.sprites
        for pop, s in zip(pool, live, strict=False):
            origin = wx.Point(s.x - SPRITE // 2, s.y - SPRITE // 2)
            pop.show_frame(s.frame(now), h.editor.ClientToScreen(origin))
        for pop in pool[len(live) :]:
            if pop.IsShown():
                pop.Hide()

    def on_idle() -> None:
        for pop in pool:
            pop.Hide()

    h.on_tick, h.on_idle = on_tick, on_idle
    h.run()


if __name__ == "__main__":
    main()
