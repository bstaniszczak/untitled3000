"""Benchmark: keystroke → paint in a real EditorView (budget p95 < 16 ms).

Opens the real MainFrame, loads a generated Python file (default 1 MB), then for each
"keystroke" inserts a character at the caret (all handlers run: modified, update-ui,
brace matching, status bar) and forces a synchronous paint.
Run: uv run python bench/keystroke.py [size_mb]
"""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

BUDGET_P95_MS = 16.0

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


def main() -> int:
    size_mb = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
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
    result: dict[str, float] = {}

    def wait_open() -> None:
        view = frame.find_view(src.resolve()) or frame.find_view(src)
        if view is None:
            wx.CallLater(20, wait_open)
            return
        wx.CallLater(300, run, view)

    def run(view) -> None:
        view.SetFocus()
        view.GotoLine(view.GetLineCount() // 2)
        view.Update()
        times = []
        for i in range(120):
            t0 = time.perf_counter()
            view.AddText("(" if i % 10 == 0 else "x")
            wx.GetApp().ProcessPendingEvents()  # update-ui, brace match, status bar
            view.Update()
            times.append((time.perf_counter() - t0) * 1000)
        times.sort()
        result["median"] = statistics.median(times)
        result["p95"] = times[int(len(times) * 0.95) - 1]
        result["max"] = times[-1]
        view.SetSavePoint()
        frame.Close(force=True)

    wx.CallLater(100, wait_open)
    wx_app.MainLoop()
    app.shutdown()
    ok = result.get("p95", 1e9) <= BUDGET_P95_MS
    print(
        f"keystroke_ms ({size_mb:g} MB): median {result['median']:.2f}, p95 {result['p95']:.2f}, "
        f"max {result['max']:.2f}  budget p95 {BUDGET_P95_MS} -> {'OK' if ok else 'OVER'}"
    )
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
