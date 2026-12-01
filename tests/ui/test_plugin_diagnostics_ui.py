"""Plugin diagnostics in the real editor (API 1.3.0): a plugin runtime (``lint``) reports
problems, shown like a language server's — squiggles, gutter dots, hover, F8, the Problems
pane, the status counts —, in files without a server and untitled tabs too. The pure rules:
tests/core/test_plugin_marks.py + tests/vectors/plugin_marks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000 import api
from untitled3000.ui.editor import decorations
from untitled3000.ui.main_frame import SB_LSP

pytestmark = pytest.mark.gui


def _view(frame: Any, tmp_path: Path, text: str, name: str = "notes.txt") -> Any:
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    frame.open_file(p)
    assert pump(lambda: frame.find_view(p.resolve()) is not None)
    return frame.find_view(p.resolve())


@pytest.fixture
def plugin(u3k: Any, tmp_path: Path) -> Iterator[Any]:
    """A running plugin ``lint`` (its runtime, as ``activate`` would get it)."""
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rec = PluginRecord("lint", tmp_path / "lint", builtin=False)
    rt = rec.runtime = PluginRuntime(u3k.app.plugins, rec)  # its commands run
    yield rt
    rt.dispose()


def _squiggles(view: Any, severity: int) -> list[tuple[int, int]]:
    """(start, end) byte ranges of a severity's indicator."""
    ind = decorations.INDICATORS[severity]
    out: list[tuple[int, int]] = []
    pos = 0
    length = view.GetLength()
    while pos < length:
        if view.IndicatorValueAt(ind, pos):
            end = view.IndicatorEnd(ind, pos)
            out.append((pos, end))
            pos = max(end, pos + 1)
        else:
            nxt = view.IndicatorEnd(ind, pos)
            pos = nxt if nxt > pos else pos + 1
    return out


def _gutter(view: Any, severity: int) -> bool:
    return view.MarkerNext(0, 1 << decorations.MARKERS[severity]) >= 0


def _plugin_store(u3k: Any) -> Any:
    return u3k.app.plugins.diagnostics.store


# == diagnostics ===============================================================================
def test_diagnostics_show_like_a_language_servers(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    view = _view(u3k, tmp_path, "select *\nfrom tbl where x = 'ą'\n")
    v = plugin.view(view)
    lint = plugin.diagnostics("sql")
    assert plugin.diagnostics("sql") is lint and lint.name == "sql"
    lint.set(
        v,
        [
            api.Diagnostic("no such table", region=api.Region(14, 17), code="E42"),
            api.Diagnostic("quote style", "warning", line=0, source="style"),
        ],
    )
    # squiggles and the gutter dot
    assert pump(lambda: _squiggles(view, 1) == [(14, 17)])
    assert _squiggles(view, 2) == [(0, 8)]  # the whole line
    assert _gutter(view, 1)
    # the Problems pane and the status counts
    pane = u3k.problems
    pane.ensure_built()
    assert pump(lambda: len(pane.rows) == 2)
    assert {(r.message, r.source, r.code) for r in pane.rows} == {
        ("no such table", "sql", "E42"),
        ("quote style", "style", ""),
    }
    assert pump(lambda: "✕ 1  ⚠ 1" in u3k.status.GetStatusText(SB_LSP))
    # the hover at the caret (no language server for a .txt file)
    feats = u3k.lsp.features
    view.GotoPos(15)
    feats.hover(view)
    assert view.CallTipActive()
    assert "no such table" in feats.hover_text_for(view)
    # F8 walks them
    view.GotoPos(0)
    feats.next_problem(view)
    assert (view.GetSelectionStart(), view.GetSelectionEnd()) == (14, 17)
    feats.next_problem(view)  # wraps around
    assert (view.GetSelectionStart(), view.GetSelectionEnd()) == (0, 8)
    # clearing
    lint.clear(v)
    assert pump(lambda: not _squiggles(view, 1) and not _squiggles(view, 2))
    assert pump(lambda: not pane.rows)


def test_diagnostics_follow_edits_and_merge_collections(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    view = _view(u3k, tmp_path, "a = 1\nb = 2\n")
    v = plugin.view(view)
    plugin.diagnostics("one").set(v, [api.Diagnostic("bad b", region=api.Region(6, 7))])
    plugin.diagnostics("two").set(v, [api.Diagnostic("bad a", "info", region=api.Region(0, 1))])
    store = _plugin_store(u3k)
    uri = store.uris()[0]
    assert len(store.get(uri)) == 2  # both collections, one file
    view.InsertText(0, "# top\n")
    assert pump(lambda: _squiggles(view, 1) == [(12, 13)])
    assert [d.range.start.line for d in store.get(uri)] == [1, 2]
    plugin.diagnostics("one").clear()  # every file of one collection
    assert [d.message for d in store.get(uri)] == ["bad a"]
    plugin.dispose()  # the plugin stops: the rest goes
    assert not store.get(uri)


def test_path_targets_open_or_not(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    other = tmp_path / "later.txt"
    other.write_bytes(b"x\nyy zz\n")
    lint = plugin.diagnostics("files")
    lint.set(other, [api.Diagnostic("zz!", region=api.Region(5, 7))])  # read in the background
    store = _plugin_store(u3k)
    assert pump(lambda: len(store) == 1)
    d = store.get(store.uris()[0])[0]
    assert (d.range.start, d.range.end) == ((1, 3), (1, 5))
    view = _view(u3k, tmp_path, "x\nyy zz\n", "later.txt")  # opened: shown at once
    assert pump(lambda: _squiggles(view, 1) == [(5, 7)])
    # a newer set wins over a read on its way
    lint.set(str(other), [api.Diagnostic("whole", line=0)])
    assert pump(lambda: _squiggles(view, 1) == [(0, 1)])
    with pytest.raises(ValueError, match="absolute"):
        lint.set("relative.txt", [])
    with pytest.raises(TypeError):
        lint.set(other, [api.Diagnostic("bad", region=(1, 2))])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        lint.set(other, [api.Diagnostic("bad")])  # neither region nor line
    with pytest.raises(ValueError):
        plugin.diagnostics("bad name")


def test_untitled_tab_diagnostics(u3k: Any, plugin: Any) -> None:
    view = u3k.new_file()
    view.SetText("SELEC 1\n")
    v = plugin.view(view)
    plugin.diagnostics("sql").set(v, [api.Diagnostic("syntax error", region=api.Region(0, 5))])
    assert pump(lambda: _squiggles(view, 1) == [(0, 5)])
    pane = u3k.problems
    pane.ensure_built()
    assert pump(lambda: len(pane.rows) == 1)
    assert pane.display_path(pane.rows[0]) == view.buffer.display_name
    assert view.hover_bound  # the mouse shows them without a language server
    store = _plugin_store(u3k)
    view.SetSavePoint()  # nothing to ask about
    assert u3k.close_view(view)
    assert pump(lambda: len(store) == 0)  # a closed untitled tab's diagnostics go
