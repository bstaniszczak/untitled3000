"""Spike 4: asyncio loop in a dedicated thread <-> wx GUI thread, under load.

Pattern:
  GUI -> async : asyncio.run_coroutine_threadsafe(coro, loop)  -> concurrent Future
  async -> GUI : wx.CallAfter(callback, result)
Load test: N concurrent tasks each posting M results; meanwhile a wx.Timer measures GUI
responsiveness (timer jitter). Also compares naive per-message CallAfter vs coalesced batches.

Run: uv run python spikes/s04_async_bridge.py
"""

from __future__ import annotations

import asyncio
import statistics
import threading
import time
from collections import deque

import wx

N_TASKS = 200
MSGS_PER_TASK = 500  # 100k messages total


class AsyncThread:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="u3k-async", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):  # noqa: ANN001, ANN201
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)


class Coalescer:
    """Collects messages from any thread; flushes to GUI in one CallAfter per batch."""

    def __init__(self, sink) -> None:  # noqa: ANN001
        self._q: deque = deque()
        self._lock = threading.Lock()
        self._scheduled = False
        self._sink = sink

    def post(self, item) -> None:  # noqa: ANN001
        with self._lock:
            self._q.append(item)
            if self._scheduled:
                return
            self._scheduled = True
        wx.CallAfter(self._flush)

    def _flush(self) -> None:
        with self._lock:
            items = list(self._q)
            self._q.clear()
            self._scheduled = False
        self._sink(items)


class Frame(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title="spike bridge", size=(400, 200))
        self.at = AsyncThread()
        self.received = 0
        self.batches = 0
        self.tick_gaps: list[float] = []
        self.last_tick = time.perf_counter()
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.on_tick, self.timer)
        self.gui_thread = threading.get_ident()
        self.wrong_thread = 0
        wx.CallLater(200, self.start_round, "naive")

    def on_tick(self, _evt: wx.TimerEvent) -> None:
        now = time.perf_counter()
        self.tick_gaps.append((now - self.last_tick) * 1000)
        self.last_tick = now

    def on_item(self, _item) -> None:  # noqa: ANN001
        if threading.get_ident() != self.gui_thread:
            self.wrong_thread += 1
        self.received += 1

    def on_batch(self, items: list) -> None:
        self.batches += 1
        for it in items:
            self.on_item(it)

    def start_round(self, mode: str) -> None:
        self.mode = mode
        self.received = 0
        self.batches = 0
        self.tick_gaps = []
        self.last_tick = time.perf_counter()
        self.timer.Start(10)
        coalescer = Coalescer(self.on_batch)
        post = (lambda x: wx.CallAfter(self.on_item, x)) if mode == "naive" else coalescer.post

        async def worker(i: int) -> None:
            for j in range(MSGS_PER_TASK):
                post((i, j))
                if j % 50 == 0:
                    await asyncio.sleep(0)

        async def main() -> float:
            t0 = time.perf_counter()
            await asyncio.gather(*(worker(i) for i in range(N_TASKS)))
            return time.perf_counter() - t0

        self.t0 = time.perf_counter()
        fut = self.at.submit(main())
        fut.add_done_callback(lambda f: wx.CallAfter(self.producer_done, f.result()))
        self.Bind(wx.EVT_IDLE, self.check_done)

    def producer_done(self, secs: float) -> None:
        self.producer_secs = secs

    def check_done(self, evt: wx.IdleEvent) -> None:
        total = N_TASKS * MSGS_PER_TASK
        if self.received < total:
            evt.RequestMore()
            return
        self.Unbind(wx.EVT_IDLE)
        self.timer.Stop()
        gaps = sorted(self.tick_gaps) or [0.0]
        print(f"[{self.mode}] {total} msgs delivered in "
              f"{(time.perf_counter() - self.t0) * 1000:.0f} ms, batches={self.batches}, "
              f"wrong_thread={self.wrong_thread}")
        print(f"   10ms-timer gaps: median {statistics.median(gaps):.1f} ms, "
              f"p95 {gaps[int(len(gaps) * .95) - 1]:.1f} ms, max {gaps[-1]:.1f} ms, "
              f"ticks={len(gaps)}")
        # Round-trip latency GUI -> async -> GUI
        if self.mode == "naive":
            wx.CallLater(200, self.start_round, "coalesced")
        else:
            wx.CallLater(100, self.roundtrip)

    def roundtrip(self) -> None:
        lat: list[float] = []

        async def echo(x: int) -> int:
            return x

        def one(k: int) -> None:
            t0 = time.perf_counter()

            def back(_f) -> None:  # noqa: ANN001
                wx.CallAfter(done, t0, k)

            self.at.submit(echo(k)).add_done_callback(back)

        def done(t0: float, k: int) -> None:
            lat.append((time.perf_counter() - t0) * 1000)
            if k < 200:
                one(k + 1)
            else:
                lat.sort()
                print(f"[roundtrip] GUI->async->GUI median {statistics.median(lat):.3f} ms, "
                      f"p95 {lat[int(len(lat) * .95) - 1]:.3f} ms, max {lat[-1]:.3f} ms")
                self.at.stop()
                self.Close()

        one(0)


def main() -> None:
    app = wx.App(False)
    Frame().Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
