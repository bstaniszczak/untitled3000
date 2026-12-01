"""Benchmark: switch between two projects with open tabs (budget 200 ms, warm).

Creates two temporary projects with N files each, opens them, then switches back and forth.
Measured: from the switch command until every tab of the target project is loaded.
Run: uv run python bench/project_switch.py [files_per_project]
"""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

from _results import record

BUDGET_MS = 200.0


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    tmp = Path(tempfile.mkdtemp())
    os.environ["U3K_HOME"] = str(tmp / "home")
    roots = []
    for name in ("alpha", "beta"):
        root = tmp / name
        root.mkdir()
        for i in range(n):
            (root / f"mod_{i}.py").write_bytes(
                b"".join(b"def f%d(x):\n    return x * %d\n\n" % (j, j) for j in range(300))
            )
        roots.append(root)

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
    times: list[float] = []
    plan = [roots[0], roots[1]] + [roots[i % 2] for i in range(8)]
    state = {"i": 0, "t0": 0.0, "phase": "setup"}

    def loaded(root: Path) -> bool:
        return len(frame.views()) == n and all(
            v.buffer.path is not None and v.buffer.path.parent == root for v in frame.views()
        )

    def step() -> None:
        i = state["i"]
        if state["phase"] == "wait":
            root = plan[i]
            if not loaded(root):
                wx.CallLater(2, step)
                return
            if i >= 2:  # first two switches populate the projects
                times.append((time.perf_counter() - state["t0"]) * 1000)
            state["i"] = i = i + 1
            if i == 2:  # open the files of both projects once
                pass
        if i >= len(plan):
            frame.Close(force=True)
            return
        root = plan[i]
        state["t0"] = time.perf_counter()
        frame.workspace.switch(root)
        if i < 2:
            for p in sorted(root.glob("*.py")):
                frame.open_file(p, focus=False)
        state["phase"] = "wait"
        wx.CallLater(2, step)

    wx.CallLater(200, step)
    wx_app.MainLoop()
    app.shutdown()
    if not times:
        print("no measurements")
        return 1
    times.sort()
    med = statistics.median(times)
    print(
        f"project_switch_ms ({n} tabs): median {med:.0f}, max {times[-1]:.0f} "
        f"(n={len(times)}) budget {BUDGET_MS:.0f} -> {'OK' if med <= BUDGET_MS else 'OVER'}"
    )
    record("project_switch_ms", med, budget=BUDGET_MS)
    record("project_switch_max_ms", times[-1])
    return 0 if med <= BUDGET_MS else 2


if __name__ == "__main__":
    sys.exit(main())
