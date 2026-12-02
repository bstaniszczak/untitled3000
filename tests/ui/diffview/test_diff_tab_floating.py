"""A diff tab moved to a floating window (F4): re-created from its source (a web view cannot
move to another window) with the same layout, its cursor line revealed; the old tab goes.
GUI test with a web view and a real temporary repository (CI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump
from tests.ui.diffview.test_diff_tab import (  # noqa: F401  (fixtures)
    Probe,
    _git_isolation,
    diff_tab,
    loaded,
    repo,
)
from tests.ui.test_git_ui import TEXT, open_doc, write

pytestmark = pytest.mark.needs_webview


def test_a_diff_tab_moves_to_a_floating_window_and_back(u3k: Any, repo: Path) -> None:  # noqa: F811
    from untitled3000.ui import diffview, tab_transfer

    write(repo / "a.txt", TEXT.replace("line 5\n", "line five\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    tab = diff_tab(u3k)
    loaded(Probe(tab))
    u3k.run_command("diff.toggle_layout")
    assert tab.controller.layout == "split"
    rows = tab.controller.doc.rows
    tab.controller.cursor = next(i for i, r in enumerate(rows) if r.text == "line five")
    key = tab.controller.source.key
    win = u3k.create_floating_window()
    new: Any = tab_transfer.transfer(u3k, tab, win.notebook)
    assert new is not None and new is not tab and win.area.holds(new)
    assert pump(lambda: not tab)  # the old tab and its web view are gone
    assert new.controller.source.key == key and new.controller.layout == "split"
    assert win.notebook.GetPageText(0) == "DIFF: a.txt"
    assert diffview.tabs(u3k) == [new]
    new_tab = diff_tab(u3k)
    assert new_tab is new
    stats = loaded(Probe(new))
    assert stats["layout"] == "split"
    assert pump(lambda: new.controller.cursor is not None, timeout=10)
    line = new.controller.doc.rows[new.controller.cursor]
    assert line.new == 5  # the revealed cursor line
    u3k.close_floating_window(win)  # back to the main window, re-created again
    assert pump(
        lambda: len(diffview.tabs(u3k)) == 1 and u3k.areas.main.holds(diffview.tabs(u3k)[0])
    )
