"""Benchmark: keystroke → paint in a real EditorView (budget p95 < 16 ms), plus GUI stalls.

Opens the real MainFrame, loads a generated Python file (default 1 MB) and types into the
middle of it with the main loop running, the way a fast typist would: lines of code at one
key every ``--interval`` ms, a pause of ``--pause`` ms after each line (so the debounced
work — outline, language servers, git gutter, plugins — runs as it does for a user).

Every key takes the editor's own key path, as the platform delivers it: ``EVT_CHAR_HOOK``
through ``MainFrame._on_char_hook`` (the key bindings), then ``EVT_KEY_DOWN`` and, when that
was not consumed, ``EVT_CHAR`` on the view (our ``_on_char`` hook, then wxSTC inserts the
character; Enter is Scintilla's own key-down command), then ``EVT_KEY_UP``. Synthetic events
need no window focus, so the numbers do not depend on what else is on the screen.

Reported:

* ``keystroke_ms``: per key, from the key event to the synchronous repaint (key handlers,
  pending events, ``Update()``) — median, p95 (the budget), max;
* ``gui_stall_ms``: the longest time the GUI thread did not get back to its event loop
  during the whole run (typing *and* pauses), measured by a 5 ms timer — what "the editor
  freezes when I stop typing" feels like. Windows timers tick every ~15.6 ms, so gaps
  below that are noise. Reported against :data:`STALL_BUDGET_MS`, not in the exit code.

Run: uv run python bench/keystroke.py [size_mb] [--lines N] [--interval MS] [--pause MS]
Exit code 2 when the keystroke p95 is over budget; 1 when the keys never reached the editor.
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

from _results import record

BUDGET_P95_MS = 16.0
STALL_BUDGET_MS = 100.0
TICK_MS = 5

CHUNK = '''class Widget{n}(Base):
    """Docstring for widget {n}."""

    def __init__(self, value: int = {n}) -> None:
        self.value = value  # comment {n}
        self.name = f"widget-{{value}}"

    def compute(self, x):
        if x > {n}:
            return [i * 2 for i in range(x) if i % 3 == 0]
        return {{"key": x, "other": 'str'}}

'''

#: one typed line (auto-closed brackets are typed over, as a user would)
TYPED_LINE = "total = compute(value, 42)\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("size_mb", nargs="?", type=float, default=1.0)
    ap.add_argument("--lines", type=int, default=8, help="lines typed (default 8)")
    ap.add_argument("--interval", type=int, default=30, help="ms between keys (default 30)")
    ap.add_argument("--pause", type=int, default=800, help="ms pause after a line (default 800)")
    ns = ap.parse_args()
    size_mb: float = ns.size_mb

    tmp = tempfile.mkdtemp()
    os.environ["U3K_HOME"] = str(Path(tmp) / "home")
    src = Path(tmp) / "big.py"
    parts, total, n = [], 0, 0
    while total < size_mb * 1024 * 1024:
        s = CHUNK.format(n=n)
        parts.append(s)
        total += len(s)
        n += 1
    src.write_bytes("".join(parts).encode())

    import wx

    from untitled3000.core.paths import default_paths
    from untitled3000.ui.app import Application, configure_wx
    from untitled3000.ui.commands import register_builtin_commands
    from untitled3000.ui.main_frame import MainFrame

    wx_app = wx.App(False)
    configure_wx()
    app = Application(default_paths())
    register_builtin_commands(app.registry)
    frame = MainFrame(app)
    frame.Show()
    frame.open_file(src)

    keys = TYPED_LINE * ns.lines
    times: list[float] = []
    gaps: list[float] = []
    state = {"last_tick": 0.0, "start_len": 0.0, "t_start": 0.0, "t_end": 0.0}
    status = {"error": ""}
    # the timer is deleted in finish(), while wx is still up: a wx.Timer left for the
    # interpreter's exit crashes the process (0xC0000005 on Windows)
    tickers = [wx.Timer()]

    def on_tick(_evt: wx.TimerEvent) -> None:
        now = time.perf_counter()
        gaps.append((now - state["last_tick"]) * 1000)
        state["last_tick"] = now

    tickers[0].Bind(wx.EVT_TIMER, on_tick)

    def key_event(kind: int, view: wx.Window, code: int) -> wx.KeyEvent:
        evt = wx.KeyEvent(kind)
        evt.SetEventObject(view)
        evt.SetId(view.GetId())
        evt.SetKeyCode(code)
        evt.SetUnicodeKey(code)
        return evt

    def press(view: wx.Window, ch: str) -> None:
        """One key, as the platform delivers it (see the module docstring)."""
        if ch == "\n":
            down = char = wx.WXK_RETURN
        else:
            down = ord(ch.upper()) if ch.isalpha() else ord(ch)  # key codes: upper case
            char = ord(ch)
        hook = key_event(wx.wxEVT_CHAR_HOOK, view, down)
        frame._on_char_hook(hook)
        if not hook.GetSkipped():
            return  # a key binding took it
        if not view.ProcessWindowEvent(key_event(wx.wxEVT_KEY_DOWN, view, down)):
            view.ProcessWindowEvent(key_event(wx.wxEVT_CHAR, view, char))
        view.ProcessWindowEvent(key_event(wx.wxEVT_KEY_UP, view, down))

    def finish(view) -> None:
        state["t_end"] = time.perf_counter()
        while tickers:
            ticker = tickers.pop()
            ticker.Stop()
            ticker.Unbind(wx.EVT_TIMER)
            del ticker  # the last reference: the C++ timer goes now
        if view.GetLength() <= state["start_len"]:
            status["error"] = "no text was inserted: the keys did not reach the editor"
        view.SetSavePoint()
        frame.Close(force=True)  # ends the main loop

    def type_key(view, i: int) -> None:
        if i >= len(keys):
            wx.CallLater(ns.pause, finish, view)
            return
        ch = keys[i]
        t0 = time.perf_counter()
        press(view, ch)
        wx.GetApp().ProcessPendingEvents()  # update-ui, brace match, status bar
        view.Update()
        times.append((time.perf_counter() - t0) * 1000)
        if i == 0 and view.GetLength() <= state["start_len"]:
            finish(view)  # the routing is broken: stop at once instead of measuring nothing
            return
        delay = ns.pause if ch == "\n" else ns.interval
        wx.CallLater(delay, type_key, view, i + 1)

    def start(view) -> None:
        view.SetFocus()
        view.GotoLine(view.GetLineCount() // 2)
        view.Update()
        state["start_len"] = view.GetLength()
        state["t_start"] = state["last_tick"] = time.perf_counter()
        tickers[0].Start(TICK_MS)
        type_key(view, 0)

    def wait_open() -> None:
        view = frame.find_view(src.resolve()) or frame.find_view(src)
        if view is None:
            wx.CallLater(20, wait_open)
            return
        wx.CallLater(300, start, view)

    wx.CallLater(100, wait_open)
    wx_app.MainLoop()  # (tearing wx down without it can crash the process)
    app.shutdown()
    if status["error"] or not times:
        print(f"keystroke_ms ({size_mb:g} MB): {status['error'] or 'no measurements'}")
        return 1
    times.sort()
    median = statistics.median(times)
    p95 = times[max(0, int(len(times) * 0.95) - 1)]
    ok = p95 <= BUDGET_P95_MS
    print(
        f"keystroke_ms ({size_mb:g} MB): median {median:.2f}, p95 {p95:.2f}, "
        f"max {times[-1]:.2f}  budget p95 {BUDGET_P95_MS} -> {'OK' if ok else 'OVER'}"
    )
    longest = max(gaps, default=0.0)
    print(
        f"gui_stall_ms ({size_mb:g} MB): longest {longest:.0f}, "
        f"over 50 ms: {sum(g > 50 for g in gaps)}, over {STALL_BUDGET_MS:g} ms: "
        f"{sum(g > STALL_BUDGET_MS for g in gaps)} ({len(times)} keys, "
        f"{state['t_end'] - state['t_start']:.1f} s)  budget {STALL_BUDGET_MS:g} -> "
        f"{'OK' if longest <= STALL_BUDGET_MS else 'OVER'} (not in the exit code)"
    )
    record("keystroke_p95_ms", p95, budget=BUDGET_P95_MS)
    record("keystroke_median_ms", median)
    record("keystroke_max_ms", times[-1])
    record("gui_stall_max_ms", longest, budget=STALL_BUDGET_MS)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
