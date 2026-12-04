"""Candidate (a): paint after Scintilla's own paint.

``--mode clientdc``: on ``EVT_STC_PAINTED`` draw the sprites with ``wx.ClientDC`` straight on
the editor window. ``--mode overlay``: the same through ``wx.Overlay`` + ``wx.DCOverlay``
(wx's tool for drawing over a window and erasing again without repainting it).
Every frame the editor is asked to repaint (``RefreshRect`` of the sprites' area) so that
the old sprite pixels are overwritten by Scintilla first; PAINTED then draws the new ones.

Run: ``uv run python spikes/effects_overlay/a_paint_after.py --auto --mode clientdc``
     (try ``--tech gdi`` on Windows; ``--wrap``; each mode on each OS)
Look for: flicker (sprite blinks / text flashes), sprites left behind, CPU, the gap p95.
"""

from __future__ import annotations

import argparse
import time

import wx
import wx.stc as stc
from common import SPRITE, Harness


def extra(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--mode", choices=["clientdc", "overlay"], default="clientdc")


def main() -> None:
    h = Harness("a_paint_after", extra=extra)
    ed = h.editor
    overlay = wx.Overlay()
    dirty = wx.Rect(0, 0, 0, 0)

    def draw(dc: wx.DC) -> None:
        now = time.perf_counter()
        for s in h.fx.sprites:
            sub = h.sheet.GetSubBitmap(wx.Rect(s.frame(now) * SPRITE, 0, SPRITE, SPRITE))
            dc.DrawBitmap(sub, s.x - SPRITE // 2, s.y - SPRITE // 2, True)

    def on_painted(evt: stc.StyledTextEvent) -> None:
        evt.Skip()
        if not h.fx.live:
            return
        dc = wx.ClientDC(ed)
        if h.args.mode == "clientdc":
            draw(dc)
        else:
            odc = wx.DCOverlay(overlay, dc)
            odc.Clear()
            draw(dc)

    def on_tick() -> None:
        nonlocal dirty
        # repaint the area the sprites cover (old + new); Scintilla then fires PAINTED
        area = wx.Rect(dirty)
        for s in h.fx.sprites:
            area = area.Union(wx.Rect(s.x - SPRITE, s.y - SPRITE, 2 * SPRITE, 2 * SPRITE))
        dirty = wx.Rect(area)
        if not area.IsEmpty():
            ed.RefreshRect(area, False)

    def on_idle() -> None:
        nonlocal dirty
        overlay.Reset()
        if not dirty.IsEmpty():
            ed.RefreshRect(dirty, False)
        dirty = wx.Rect(0, 0, 0, 0)

    ed.Bind(stc.EVT_STC_PAINTED, on_painted)
    h.on_tick, h.on_idle = on_tick, on_idle
    h.run()


if __name__ == "__main__":
    main()
