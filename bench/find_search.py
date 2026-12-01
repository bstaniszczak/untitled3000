"""Benchmark: the find panel's search-as-you-type and Find in Files result parsing.

* Search as you type: the find panel's incremental search (what one pause in typing costs
  on the GUI thread) for short queries in a ~2 MB Python file, in a hidden MainFrame.
* A pathological regular expression (catastrophic backtracking) on one line: how long the
  GUI thread is blocked before the search gives up.
* Find in Files: parsing one ``rg --json`` match line from a minified file (one long line,
  one non-ASCII character, many submatches), as the async loop does.

Run: uv run python bench/find_search.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from _results import record

BUDGET_AS_YOU_TYPE_S = 0.15  # one search as you type (GUI thread; gives up after 0.1 s)
BUDGET_ENTER_S = 1.5  # Enter on a pattern that never finishes: blocked until it gives up

CHUNK = '''class Widget{n}(Base):
    """Docstring for widget {n}."""

    def __init__(self, value: int = {n}) -> None:
        self.value = value  # comment {n}
        self.name = f"widget-{{value}}"

'''


def _rg_line(chars: int) -> bytes:
    """One rg --json "match" message: a line of ``chars`` chars, a match every 3 chars."""
    text = "ż" + "ab," * (chars // 3)
    raw = text.encode()
    subs = []
    pos = len("ż".encode())
    while pos + 3 <= len(raw):
        subs.append({"match": {"text": "b"}, "start": pos + 1, "end": pos + 2})
        pos += 3
    msg = {
        "type": "match",
        "data": {
            "path": {"text": "min.js"},
            "lines": {"text": text + "\n"},
            "line_number": 1,
            "absolute_offset": 0,
            "submatches": subs,
        },
    }
    return json.dumps(msg).encode()


def bench_rg_parse() -> None:
    from untitled3000.core.ignore import IgnoreRules
    from untitled3000.services.search.model import SearchQuery, SearchScope
    from untitled3000.services.search.rg import RgJsonParser

    root = tempfile.mkdtemp()
    scope = SearchScope(root, IgnoreRules.for_root(root))
    for chars in (50_000, 100_000, 400_000):
        line = _rg_line(chars)
        parser = RgJsonParser(scope, SearchQuery("b"))
        t0 = time.perf_counter()
        lm = parser.feed(line)
        dt = time.perf_counter() - t0
        assert lm is not None
        print(
            f"rg --json line of {chars // 1000} kB, {len(lm.submatches)} submatches: "
            f"{dt * 1000:8.1f} ms",
            flush=True,
        )


def bench_results_pane(frame: object) -> None:
    """Appending one batch of 1000 result lines (20 files) to the Find Results pane."""
    from untitled3000.services.search.model import make_line

    res = frame.find_results  # type: ignore[attr-defined]
    root = tempfile.mkdtemp()
    batch = [
        make_line(
            root,
            f"pkg/mod{i // 50}.py",
            i + 1,
            f"    żółw = needle({i}) + needle",
            [(13, 19), (26, 32)],
        )
        for i in range(1000)
    ]
    res._clear()
    t0 = time.perf_counter()
    res._add_batch(batch)
    dt = time.perf_counter() - t0
    print(f"Find Results: one batch of 1000 lines: {dt * 1000:8.1f} ms", flush=True)
    record("find_results_batch_1000_ms", dt * 1000)
    res._clear()


def _panel_searches(frame: object) -> bool:
    """Search as you type in a ~2 MB file and two pathological patterns; True = in budget."""
    panel = frame.find_panel  # type: ignore[attr-defined]
    view = frame.new_file()  # type: ignore[attr-defined]
    parts, total, n = [], 0, 0
    while total < 2 * 1024 * 1024 - 300:
        s = CHUNK.format(n=n)
        parts.append(s)
        total += len(s)
        n += 1
    view.SetText("".join(parts))
    view.GotoPos(0)
    for b in (panel.regex, panel.case, panel.word, panel.in_sel):
        b.SetValue(False)
    ok = True
    worst = 0.0
    for q in ("e", "se", "sel", "self"):
        panel.find_text.ChangeValue(q)
        t0 = time.perf_counter()
        panel.refresh(incremental=True)
        dt = time.perf_counter() - t0
        ok = ok and dt <= BUDGET_AS_YOU_TYPE_S
        worst = max(worst, dt)
        print(
            f"search as you type, {view.GetLength() / 1e6:.1f} MB, {q!r:7}: {dt * 1000:8.1f} ms "
            f"({len(panel.matches)} matches kept)",
            flush=True,
        )
    record("as_you_type_max_ms", worst * 1000, budget=BUDGET_AS_YOU_TYPE_S * 1000)
    panel.regex.SetValue(True)
    # Python's re needs ~6 s for the first one (minutes for a few more a's); the second one
    # backtracks for ages in any backtracking engine
    runaway = (("(a+)+$", "a" * 26 + "b"), ("(a|aa)+$", "a" * 60 + "b"))
    for k, (pattern, line) in enumerate(runaway, 1):
        view.SetText(line + "\n")
        panel.find_text.ChangeValue(pattern)
        for incremental in (True, False):
            t0 = time.perf_counter()
            panel.refresh(incremental=incremental)
            dt = time.perf_counter() - t0
            budget = BUDGET_AS_YOU_TYPE_S if incremental else BUDGET_ENTER_S
            ok = ok and dt <= budget
            name = "as_you_type" if incremental else "enter"
            record(f"runaway_regex_{k}_{name}_ms", dt * 1000, budget=budget * 1000)
            kind = "as you type" if incremental else "Enter      "
            print(
                f"pathological regex {pattern:9} {kind}: GUI blocked {dt * 1000:8.1f} ms "
                f"(info: {panel.info.GetLabel()!r})",
                flush=True,
            )
    view.SetSavePoint()
    return ok


def bench_gui() -> bool:
    import wx

    from untitled3000.core.paths import default_paths
    from untitled3000.ui.app import Application, configure_wx
    from untitled3000.ui.commands import register_builtin_commands
    from untitled3000.ui.main_frame import MainFrame

    wx_app = wx.App(False)
    configure_wx()
    app = Application(default_paths())
    register_builtin_commands(app.registry)
    frame = MainFrame(app)  # never shown: nothing appears on the screen
    result = {"ok": False}

    def run() -> None:
        try:
            bench_results_pane(frame)
            result["ok"] = _panel_searches(frame)
        finally:
            frame.Close(force=True)  # ends the main loop

    wx.CallAfter(run)
    wx_app.MainLoop()  # (tearing wx down without it can crash the process)
    app.shutdown()
    return result["ok"]


def main() -> int:
    tmp = tempfile.mkdtemp()
    os.environ["U3K_HOME"] = str(Path(tmp) / "home")
    bench_rg_parse()
    ok = bench_gui()
    print(
        f"budgets: as you type {BUDGET_AS_YOU_TYPE_S * 1000:g} ms, Enter on a pathological "
        f"pattern {BUDGET_ENTER_S:g} s -> {'OK' if ok else 'OVER'}"
    )
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
