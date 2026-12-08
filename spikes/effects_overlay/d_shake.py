"""Shaking a view without touching the document.

``--how move``    move the editor window inside its parent by (dx, dy) for ~300 ms; the
                  parent's background shows in the exposed strip; the exact rect is restored
                  at the end. Siblings (minimap, sticky panel) are not moved here; a real one
                  moves them with the editor.
``--how margin``  jiggle ``SetMarginLeft`` (horizontal only; the text area is re-laid out).
``--how xoffset`` jiggle ``SetXOffset`` (horizontal scroll: clamped at 0, changes the scroll
                  position the user sees -> must be restored).
Never changes the text, the undo history, the caret or the selection.

Run: ``uv run python spikes/effects_overlay/d_shake.py --how move`` (press F5 or Enter in the
editor to shake; ``--auto`` shakes every 600 ms). Look for tearing / flicker while it moves,
the exposed strip, and that the editor is back at EXACTLY the same rect afterwards (printed).
"""

from __future__ import annotations

import argparse
import math
import time

import wx
from common import Harness


def extra(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--how", choices=["move", "margin", "xoffset"], default="move")
    ap.add_argument("--amp", type=int, default=6, help="amplitude in pixels")


def main() -> None:
    h = Harness("d_shake", extra=extra)
    ed = h.editor
    amp = h.args.amp
    duration = 0.3
    base = wx.Rect()
    start = 0.0
    timer = wx.Timer(h.frame)
    shake_timer = wx.Timer(h.frame)

    def apply(dx: int, dy: int) -> None:
        if h.args.how == "move":
            ed.SetSize(base.x + dx, base.y + dy, base.width, base.height)
        elif h.args.how == "margin":
            ed.SetMarginLeft(max(0, 2 + dx))
        else:
            ed.SetXOffset(max(0, dx + amp))

    def finish() -> None:
        timer.Stop()
        if h.args.how == "move":
            ed.SetSize(base)
        elif h.args.how == "margin":
            ed.SetMarginLeft(1)  # the editor would restore the margin it had before
        else:
            ed.SetXOffset(0)  # ... and the scroll position it had before
        print("shake done; rect:", ed.GetRect().Get(), "was:", base.Get(), flush=True)

    def on_timer(_e: wx.TimerEvent) -> None:
        t0 = time.perf_counter()
        t = (time.perf_counter() - start) / duration
        if t >= 1:
            finish()
        else:
            decay = 1 - t
            apply(int(amp * decay * math.sin(t * 40)), int(amp * decay * math.cos(t * 53)))
        h.stats.record(time.perf_counter() - t0)

    def shake() -> None:
        nonlocal base, start
        if timer.IsRunning():
            return
        base = ed.GetRect()
        start = time.perf_counter()
        timer.Start(16)

    def on_key(e: wx.KeyEvent) -> None:
        if e.GetKeyCode() in (wx.WXK_F5, wx.WXK_RETURN):
            shake()
        e.Skip()

    h.frame.Bind(wx.EVT_TIMER, on_timer, timer)
    ed.Bind(wx.EVT_KEY_DOWN, on_key)
    if h.args.auto:
        h.args.auto = False  # this script does not type
        h.frame.Bind(wx.EVT_TIMER, lambda _e: shake(), shake_timer)
        shake_timer.Start(600)
    h.run()


if __name__ == "__main__":
    main()
