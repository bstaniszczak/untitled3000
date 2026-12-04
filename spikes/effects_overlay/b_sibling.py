"""Candidate (b): a transparent sibling window raised over the editor.

The sticky-scroll panel (``ui/editor/sticky.py``) is the existing precedent: a ``wx.Window`` in
the editor's *parent*, raised over it (a child of the Scintilla window would be painted over
by its Direct2D surface), with ``platform.clip_siblings`` giving the editor ``WS_CLIPSIBLINGS``
(Windows). That panel is opaque. This script tries the transparent version:
``SetBackgroundStyle(wx.BG_STYLE_TRANSPARENT)`` and prints ``IsTransparentBackgroundSupported``.
Mouse events are forwarded to the editor by hand (the click-through the panel needs: it covers
the whole editor).

On Windows a child window is not transparent unless it is layered (``WS_EX_LAYERED`` on a child
works from Windows 8 on); ``--layered`` sets it with ctypes (spike only: in the editor this
would live in ``untitled3000/platform/``) with a colour key (black = see-through). Expect plain
wx on Windows to show an OPAQUE panel without it; that is a result worth writing down.

Run: ``uv run python spikes/effects_overlay/b_sibling.py --auto [--layered]``
Look for: is the editor visible through the panel, flicker of the text, clicks / wheel /
selection by mouse still working (forwarded), focus staying in the editor.
"""

from __future__ import annotations

import argparse
import sys
import time

import wx
from common import SPRITE, Harness


def extra(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--layered", action="store_true", help="Windows: WS_EX_LAYERED on the panel")


class Layer(wx.Window):
    def __init__(self, parent: wx.Window, h: Harness) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.TRANSPARENT_WINDOW)
        self.h = h
        self.SetBackgroundStyle(wx.BG_STYLE_TRANSPARENT)
        self.Bind(wx.EVT_PAINT, self.on_paint)
        self.Bind(wx.EVT_ERASE_BACKGROUND, lambda e: None)
        for ev in (
            wx.EVT_LEFT_DOWN,
            wx.EVT_LEFT_UP,
            wx.EVT_LEFT_DCLICK,
            wx.EVT_RIGHT_DOWN,
            wx.EVT_MOTION,
            wx.EVT_MOUSEWHEEL,
        ):
            self.Bind(ev, self.forward)

    def AcceptsFocus(self) -> bool:
        return False

    def forward(self, evt: wx.MouseEvent) -> None:
        evt.SetEventObject(self.h.editor)
        self.h.editor.GetEventHandler().ProcessEvent(evt)

    def on_paint(self, _evt: wx.PaintEvent) -> None:
        dc = wx.PaintDC(self)
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return
        now = time.perf_counter()
        for s in self.h.fx.sprites:
            sub = self.h.sheet.GetSubBitmap(wx.Rect(s.frame(now) * SPRITE, 0, SPRITE, SPRITE))
            gc.DrawBitmap(sub, s.x - SPRITE // 2, s.y - SPRITE // 2, SPRITE, SPRITE)


def make_layered(win: wx.Window) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    gwl_exstyle, ws_ex_layered = -20, 0x80000
    hwnd = win.GetHandle()
    style = user32.GetWindowLongPtrW(hwnd, gwl_exstyle)
    user32.SetWindowLongPtrW(hwnd, gwl_exstyle, style | ws_ex_layered)
    user32.SetLayeredWindowAttributes(hwnd, 0x000000, 255, 0x1)  # LWA_COLORKEY: black = clear


def main() -> None:
    h = Harness("b_sibling", extra=extra)
    print(
        "transparent background supported:", h.panel.IsTransparentBackgroundSupported(), flush=True
    )
    layer = Layer(h.panel, h)
    if sys.platform == "win32":
        try:
            from untitled3000 import platform

            platform.clip_siblings(int(h.editor.GetHandle()))  # as EditorView does
        except ImportError as e:  # run outside the repo's environment: just say so
            print("clip_siblings not available:", e)
        if h.args.layered:
            make_layered(layer)

    def place(evt: wx.SizeEvent | None = None) -> None:
        layer.SetSize(h.editor.GetRect())
        layer.Raise()
        if evt:
            evt.Skip()

    h.frame.Bind(wx.EVT_SIZE, place)
    wx.CallAfter(place)
    h.on_tick = layer.Refresh  # the whole layer; a real one would invalidate the sprites' rects
    h.on_idle = layer.Refresh
    h.run()


if __name__ == "__main__":
    main()
