"""Shared pieces of the S0 spike scripts (throwaway; no editor needed, only wxPython).

* ``make_sheet``  - a procedural sprite sheet (a strip of ``FRAMES`` frames, 24 px, alpha),
  so the scripts need no image files. A real effect layer would load a PNG strip the same way.
* ``Effects``     - the live sprites: ``spawn`` (capped at ``MAX_LIVE``), ``step`` (age them).
* ``Harness``     - the window (a StyledTextCtrl with text), the **idle rule** (a 16 ms timer
  runs only while an effect is live; it stops by itself and says so), auto typing
  (``--auto``: 30 chars/s at the caret, every char spawns one sprite, ~30 live at once),
  and timing statistics printed every 2 s and on exit.

What the numbers mean: ``tick`` = time spent in our per-frame code (moving / refreshing /
drawing), ``gap`` = time between two timer ticks (16 ms asked). Neither measures when the
pixels reach the screen: judge flicker and tearing with your eyes and write it down.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

import wx
import wx.stc as stc

FRAMES = 8
SPRITE = 24
MAX_LIVE = 32
LIFE = 1.0  # seconds a sprite lives
TICK_MS = 16


def make_sheet() -> wx.Bitmap:
    """A horizontal strip: frame i is a ring that grows and fades."""
    bmp = wx.Bitmap(FRAMES * SPRITE, SPRITE, 32)
    bmp.UseAlpha(True)
    dc = wx.MemoryDC(bmp)
    dc.SetBackground(wx.Brush(wx.Colour(0, 0, 0, 0)))
    dc.Clear()
    gc = wx.GraphicsContext.Create(dc)
    for i in range(FRAMES):
        t = i / (FRAMES - 1)
        gc.SetPen(wx.Pen(wx.Colour(255, 170, 40, int(255 * (1 - t) ** 0.5)), 3))
        gc.SetBrush(wx.Brush(wx.Colour(255, 220, 90, int(160 * (1 - t)))))
        r = 3 + 8 * t
        gc.DrawEllipse(i * SPRITE + SPRITE / 2 - r, SPRITE / 2 - r, 2 * r, 2 * r)
    del gc
    dc.SelectObject(wx.NullBitmap)
    return bmp


@dataclass
class Sprite:
    x: int
    y: int
    born: float

    def frame(self, now: float) -> int:
        return min(FRAMES - 1, int((now - self.born) / LIFE * FRAMES))

    def alive(self, now: float) -> bool:
        return now - self.born < LIFE


class Effects:
    def __init__(self) -> None:
        self.sprites: list[Sprite] = []
        self.dropped = 0

    def spawn(self, x: int, y: int) -> None:
        if len(self.sprites) >= MAX_LIVE:
            self.dropped += 1  # the real thing: the oldest could go instead
            return
        self.sprites.append(Sprite(x, y, time.perf_counter()))

    def step(self) -> None:
        now = time.perf_counter()
        self.sprites = [s for s in self.sprites if s.alive(now)]

    @property
    def live(self) -> bool:
        return bool(self.sprites)


def _p(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))]


class Stats:
    def __init__(self, name: str) -> None:
        self.name = name
        self.tick: list[float] = []
        self.gap: list[float] = []
        self._last: float | None = None
        self._printed = time.perf_counter()

    def record(self, tick_s: float) -> None:
        now = time.perf_counter()
        if self._last is not None:
            self.gap.append((now - self._last) * 1000)
        self._last = now
        self.tick.append(tick_s * 1000)
        if now - self._printed > 2:
            self.report()

    def idle(self) -> None:
        self._last = None

    def report(self) -> None:
        self._printed = time.perf_counter()
        if len(self.tick) < 5:
            return
        gap = self.gap or [0.0]
        print(
            f"[{self.name}] frames={len(self.tick)} "
            f"tick ms: mean={statistics.mean(self.tick):.2f} p95={_p(self.tick, 0.95):.2f} "
            f"max={max(self.tick):.2f} | gap ms: mean={statistics.mean(gap):.1f} "
            f"p95={_p(gap, 0.95):.1f} max={max(gap):.1f}",
            flush=True,
        )
        self.tick.clear()
        self.gap.clear()


class Harness:
    """Window + editor + timer. A candidate sets ``h.on_tick`` (called every frame while
    effects are live) and ``h.on_idle`` (called once when the last effect is gone)."""

    def __init__(
        self,
        name: str,
        *,
        extra: Callable[[argparse.ArgumentParser], None] | None = None,
    ) -> None:
        ap = argparse.ArgumentParser(description=name)
        ap.add_argument("--auto", action="store_true", help="type 30 chars/s by itself")
        ap.add_argument("--seconds", type=float, default=0, help="quit after N seconds")
        ap.add_argument(
            "--tech",
            choices=["directwrite", "gdi"],
            default="directwrite",
            help="Scintilla technology (Windows only)",
        )
        ap.add_argument("--wrap", action="store_true", help="word wrap on")
        if extra:
            extra(ap)
        self.args = ap.parse_args()
        self.name = name
        self.app = wx.App()
        self.frame = wx.Frame(None, title=name, size=(900, 600))
        self.panel = wx.Panel(self.frame)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.editor = stc.StyledTextCtrl(self.panel, style=wx.BORDER_NONE)
        sizer.Add(self.editor, 1, wx.EXPAND)
        self.panel.SetSizer(sizer)
        self.editor.SetMarginWidth(0, 48)
        if sys.platform == "win32" and self.args.tech == "directwrite":
            self.editor.SetTechnology(stc.STC_TECHNOLOGY_DIRECTWRITE)
        if self.args.wrap:
            self.editor.SetWrapMode(stc.STC_WRAP_WORD)
        text = "\n".join(
            f"line {i}: the quick brown fox jumps over the lazy dog" for i in range(400)
        )
        self.editor.SetText(text)
        self.editor.GotoPos(self.editor.PositionFromLine(5))
        self.fx = Effects()
        self.stats = Stats(name)
        self.sheet = make_sheet()
        self.on_tick: Callable[[], None] = lambda: None
        self.on_idle: Callable[[], None] = lambda: None
        self.timer = wx.Timer(self.frame)
        self.frame.Bind(wx.EVT_TIMER, self._tick, self.timer)
        self.editor.Bind(wx.EVT_CHAR, self._char)
        self.frame.Bind(wx.EVT_CLOSE, self._close)
        self.auto = wx.Timer(self.frame)
        self._typed = 0

    # -- typing and spawning ---------------------------------------------------------------
    def caret_point(self) -> tuple[int, int]:
        p = self.editor.PointFromPosition(self.editor.GetCurrentPos())
        return p.x, p.y

    def _char(self, evt: wx.KeyEvent) -> None:
        evt.Skip()
        wx.CallAfter(self.spawn_at_caret)

    def spawn_at_caret(self) -> None:
        self.fx.spawn(*self.caret_point())
        self.wake()

    def start_auto(self) -> None:
        self.frame.Bind(wx.EVT_TIMER, self._auto, self.auto)
        self.auto.Start(33)
        self.editor.SetFocus()

    def _auto(self, _evt: wx.TimerEvent) -> None:
        self.editor.AddText("abcdefghij"[self._typed % 10])
        self._typed += 1
        if self._typed % 40 == 0:
            self.editor.AddText("\n")
        self.spawn_at_caret()

    # -- the idle rule: no timer when nothing is live ---------------------------------------
    def wake(self) -> None:
        if not self.timer.IsRunning():
            self.timer.Start(TICK_MS)

    def _tick(self, _evt: wx.TimerEvent) -> None:
        t0 = time.perf_counter()
        self.fx.step()
        self.on_tick()
        self.stats.record(time.perf_counter() - t0)
        if not self.fx.live:
            self.timer.Stop()
            self.stats.idle()
            self.on_idle()
            print(
                f"[{self.name}] idle: timer stopped (dropped by cap: {self.fx.dropped})", flush=True
            )

    def _close(self, evt: wx.CloseEvent) -> None:
        self.stats.report()
        evt.Skip()

    def run(self) -> None:
        self.frame.Show()
        if self.args.auto:
            self.start_auto()
        if self.args.seconds:
            wx.CallLater(int(self.args.seconds * 1000), self.frame.Close)
        print(
            f"{self.name}: wx {wx.version()} on {sys.platform}; type in the editor (or --auto)",
            flush=True,
        )
        self.app.MainLoop()
