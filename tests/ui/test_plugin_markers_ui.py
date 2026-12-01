"""Plugin margin markers and region markers in the real editor (API 1.3.0): a plugin runtime
(``lint``) marks lines in the plugin gutter column, draws region bars and rules; they follow
edits, run commands on a click and go when the plugin stops. The pure rules:
tests/core/test_plugin_marks.py + tests/vectors/plugin_marks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import wx.stc as stc

from tests.ui.conftest import pump
from untitled3000 import api
from untitled3000.ui.editor.styling import MARGIN_PLUGIN
from untitled3000.ui.plugins import decor, margins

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


# == margin markers ============================================================================
def test_margin_markers_show_shift_and_run(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    view = _view(u3k, tmp_path, "# %%\nprint(1)\n# %%\nprint(2)\n", "nb.py")
    v = plugin.view(view)
    ran: list[dict[str, Any]] = []
    plugin.commands.register("lint.run_cell", lambda ctx, **args: ran.append(args))
    assert view.GetMarginWidth(MARGIN_PLUGIN) == 0
    v.set_margin_markers(
        "exec",
        {
            1: api.MarginMarker("12", tooltip="ran 12", command="lint.run_cell", args={"n": 1}),
            3: api.MarginMarker(icon="refresh", color="#00aa00"),
        },
    )
    assert view.GetMarginWidth(MARGIN_PLUGIN) > 0
    assert view.MarginGetText(1) == "12"
    assert view.MarginGetText(3) == "↻"
    assert view.MarginGetStyle(1) != view.MarginGetStyle(3)  # another colour
    # a second key on the same line: side by side
    v.set_margin_markers("state", {1: api.MarginMarker(icon="check")})
    assert view.MarginGetText(1) == "12 ✓"
    # the tooltip and the click
    left = sum(view.GetMarginWidth(m) for m in range(MARGIN_PLUGIN))
    y = view.PointFromPosition(view.PositionFromLine(1)).y + 2
    right = left + view.GetMarginWidth(MARGIN_PLUGIN)
    assert margins.tooltip_at(view, right - 3, y) == "ran 12"  # the check: the line's tooltips
    assert margins.tooltip_at(view, left, y) == "ran 12"  # over the "12"
    assert margins.tooltip_at(view, right + 5, y) == ""  # outside the column
    st = margins.state(view)
    assert st is not None
    assert margins.run_marker(view, st.cells[1].marks[0], 1)
    assert ran == [{"n": 1, "line": 1}]
    # edits move them
    view.InsertText(0, "import x\n")
    assert pump(lambda: view.MarginGetText(2) == "12 ✓")
    assert view.MarginGetText(4) == "↻"
    assert sorted(st.marks[("lint", "exec")]) == [2, 4]
    # clearing
    v.clear_margin_markers("state")
    assert pump(lambda: view.MarginGetText(2) == "12")
    v.clear_decorations()  # all of the plugin's, markers included
    assert view.MarginGetText(2) == ""
    assert view.GetMarginWidth(MARGIN_PLUGIN) == 0
    with pytest.raises(ValueError):
        v.set_margin_markers("k", {0: api.MarginMarker(text="1234")})
    with pytest.raises(TypeError):
        v.set_margin_markers("k", {0: "x"})  # type: ignore[dict-item]
    with pytest.raises(TypeError):
        v.set_margin_markers("k", {"0": api.MarginMarker("1")})  # type: ignore[dict-item]


def test_margin_click_event_runs_the_command(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    view = _view(u3k, tmp_path, "a\nb\n")
    ran: list[dict[str, Any]] = []
    plugin.commands.register("lint.toggle", lambda ctx, **args: ran.append(args))
    plugin.view(view).set_margin_markers(
        "k", {1: api.MarginMarker(icon="dot", command="lint.toggle")}
    )
    evt = stc.StyledTextEvent(stc.wxEVT_STC_MARGINCLICK, view.GetId())
    evt.SetEventObject(view)
    evt.SetMargin(MARGIN_PLUGIN)
    evt.SetPosition(view.PositionFromLine(1))
    view.GetEventHandler().ProcessEvent(evt)
    assert pump(lambda: ran == [{"line": 1}])


# == region markers ============================================================================
def test_region_markers_bars_and_rules(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    text = "".join(f"line {i}\n" for i in range(10))
    view = _view(u3k, tmp_path, text, "cells.py")
    v = plugin.view(view)
    v.set_region_markers(
        "cells",
        [
            api.RegionMarker(0, 2, "band", "#336699", "Cell 1"),
            api.RegionMarker(3, 5, "separator", label="Load data"),
            api.RegionMarker(6, 8, "box", "#aa5500", "Plot"),
        ],
    )
    # bars in the column (lines 0-2 and 6-8), none for the separator
    assert view.GetMarginWidth(MARGIN_PLUGIN) == margins.BAND_WIDTH
    assert [view.MarginGetText(i) for i in range(10)] == [" "] * 3 + [""] * 3 + [" "] * 3 + [""]
    # rules: above line 3 (below line 2) with the label, above 6 and below 8
    assert decor.annotation_lines(view) == {2: "  Load data", 5: "  Plot", 8: " "}
    assert view.AnnotationGetText(2) == "  Load data"
    # edits move them; a deleted region goes
    view.InsertText(0, "new\n")
    assert pump(lambda: decor.annotation_lines(view) == {3: "  Load data", 6: "  Plot", 9: " "})
    assert view.MarginGetText(1) == " " and view.MarginGetText(0) == ""
    start, end = view.PositionFromLine(7), view.PositionFromLine(10)
    view.DeleteRange(start, end - start)  # the box's lines
    assert pump(lambda: decor.annotation_lines(view) == {3: "  Load data"})
    # plugin notes and rules share a line
    v.annotate("note", 3, "a note")
    assert view.AnnotationGetText(3) == "a note\n  Load data"
    v.clear_region_markers()
    assert decor.annotation_lines(view) == {3: "a note"}
    assert view.GetMarginWidth(MARGIN_PLUGIN) == 0
    with pytest.raises(ValueError):
        v.set_region_markers("k", [api.RegionMarker(3, 1)])
    with pytest.raises(TypeError):
        v.set_region_markers("k", [(0, 1)])  # type: ignore[list-item]


def test_notes_follow_edits(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    view = _view(u3k, tmp_path, "a\nb\nc\n")
    v = plugin.view(view)
    v.annotate("k", 1, "about b")
    view.InsertText(0, "top\n")
    assert decor.annotation_lines(view) == {2: "about b"}
    v.annotate("k", 2, None)  # the note's line now
    assert decor.annotation_lines(view) == {}
    assert view.AnnotationGetText(2) == ""


def test_markers_go_when_the_plugin_stops_and_survive_a_theme_change(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    view = _view(u3k, tmp_path, "a\nb\nc\n")
    v = plugin.view(view)
    v.set_margin_markers("k", {0: api.MarginMarker("1", color="#ff0000")})
    v.set_region_markers("r", [api.RegionMarker(1, 2, "box")])
    style = view.MarginGetStyle(0)
    u3k.configure_view(view)  # what a theme / font change does
    assert view.MarginGetText(0) == "1"
    assert view.StyleGetForeground(style).Red() == 255  # redefined after StyleClearAll
    assert decor.annotation_lines(view) == {0: " ", 2: " "}
    plugin.dispose()
    assert view.MarginGetText(0) == ""
    assert view.GetMarginWidth(MARGIN_PLUGIN) == 0
    assert decor.annotation_lines(view) == {}


# == highlight slots ===========================================================================
def test_a_key_cleared_everywhere_gives_its_highlight_slot_back(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    one = _view(u3k, tmp_path, "alpha beta gamma\n", "one.txt")
    two = _view(u3k, tmp_path, "delta epsilon\n", "two.txt")
    free = len(decor._free)  # pyright: ignore[reportPrivateUsage]
    v1, v2 = plugin.view(one), plugin.view(two)
    v1.highlight("hits", [api.Region(0, 5)])
    v2.highlight("hits", [api.Region(0, 5)])
    assert len(decor._free) == free - 1  # pyright: ignore[reportPrivateUsage]
    v1.clear_decorations("hits")  # still shown in the other tab: kept
    assert len(decor._free) == free - 1  # pyright: ignore[reportPrivateUsage]
    v2.clear_decorations("hits")  # nowhere any more: back in the pool
    assert len(decor._free) == free  # pyright: ignore[reportPrivateUsage]
    # all slots in use: the message says how to free one
    keys = [f"k{i}" for i in range(free + 1)]
    with pytest.raises(decor.PoolExhausted, match=r"clear_decorations\(key\)"):
        for k in keys:
            v1.highlight(k, [api.Region(0, 1)])
    v1.clear_decorations()
    assert len(decor._free) == free  # pyright: ignore[reportPrivateUsage]
