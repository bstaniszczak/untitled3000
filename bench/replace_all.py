"""Benchmark: Find / Replace All / Undo / Redo in a real (hidden) editor.

Builds the real MainFrame without showing it, fills a new CRLF tab with ``N`` lines holding
one match each, and times (all on the GUI thread, like a user would wait for them):

* the find panel's search for the query (all matches + highlights),
* Replace All (one undo step),
* Undo and Redo of it (``editor.undo`` / ``editor.redo``: the multi-caret aware variants).

A stand-in language-server listener posts to the async loop like ``LspManager`` does, so the
cost of a thread hop per notification shows up too.
Budget: Replace All, Undo and Redo of 10 000 replacements each under 1 s.
Run: uv run python bench/replace_all.py [N ...]   (default: 10000 100000)
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

from _results import record

BUDGET_10K_S = 1.0


def main() -> int:
    sizes = [int(a) for a in sys.argv[1:]] or [10_000, 100_000]
    tmp = tempfile.mkdtemp()
    os.environ["U3K_HOME"] = str(Path(tmp) / "home")

    import wx
    import wx.stc as stc

    from untitled3000.core.paths import default_paths
    from untitled3000.ui.app import Application, configure_wx
    from untitled3000.ui.commands import register_builtin_commands
    from untitled3000.ui.main_frame import MainFrame

    wx_app = wx.App(False)
    configure_wx()
    app = Application(default_paths())
    register_builtin_commands(app.registry)
    frame = MainFrame(app)  # never shown: nothing appears on the screen
    panel = frame.find_panel
    hops = [0]

    def listener(_view: object, *_args: object) -> None:  # LspManager._post stand-in
        hops[0] += 1
        app.runtime.call_soon(lambda: None)

    result = {"over": False}

    def run() -> None:
        try:
            over = False
            for n in sizes:
                view = frame.new_file()
                view.SetEOLMode(stc.STC_EOL_CRLF)
                view.SetText("".join(f"row {i}: alpha = beta;\r\n" for i in range(n)))
                view.EmptyUndoBuffer()
                view.on_text_changed = listener
                view.GotoPos(0)
                panel.find_text.ChangeValue("alpha")
                panel.replace_text.ChangeValue("gamma_delta")
                for b in (panel.regex, panel.case, panel.word, panel.in_sel):
                    b.SetValue(False)

                t0 = time.perf_counter()
                panel.refresh()
                t_find = time.perf_counter() - t0
                found = len(panel.matches)

                hops[0] = 0
                t0 = time.perf_counter()
                panel.replace_everything()
                t_replace = time.perf_counter() - t0
                replace_hops = hops[0]
                assert view.GetText().count("gamma_delta") == n, "replace all did not replace all"

                t0 = time.perf_counter()
                frame.run_command("editor.undo")
                t_undo = time.perf_counter() - t0
                assert "gamma_delta" not in view.GetText(), "undo is not one step"

                t0 = time.perf_counter()
                frame.run_command("editor.redo")
                t_redo = time.perf_counter() - t0
                assert view.GetText().count("gamma_delta") == n

                view.on_text_changed = None
                view.SetSavePoint()
                verdict = ""
                budget = BUDGET_10K_S * 1000 if n == 10_000 else None
                record(f"find_{n}_ms", t_find * 1000)
                record(f"replace_all_{n}_ms", t_replace * 1000, budget=budget)
                record(f"undo_{n}_ms", t_undo * 1000, budget=budget)
                record(f"redo_{n}_ms", t_redo * 1000, budget=budget)
                if n == 10_000:
                    ok = max(t_replace, t_undo, t_redo) <= BUDGET_10K_S
                    over = over or not ok
                    verdict = f"  budget {BUDGET_10K_S:g} s -> {'OK' if ok else 'OVER'}"
                print(
                    f"N={n:>7}: find {t_find * 1000:8.1f} ms ({found} matches)  "
                    f"replace all {t_replace * 1000:8.1f} ms ({replace_hops} thread hops)  "
                    f"undo {t_undo * 1000:8.1f} ms  redo {t_redo * 1000:8.1f} ms{verdict}",
                    flush=True,
                )

            result["over"] = over
        finally:
            frame.Close(force=True)  # ends the main loop

    wx.CallAfter(run)
    wx_app.MainLoop()  # (tearing wx down without it can crash the process)
    app.shutdown()
    return 2 if result["over"] else 0


if __name__ == "__main__":
    sys.exit(main())
