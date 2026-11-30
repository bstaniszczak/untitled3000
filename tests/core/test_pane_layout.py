"""Single panes of AUI perspective strings (``core/pane_layout.py``); vectors:
``tests/vectors/pane_layout/``."""

from __future__ import annotations

from untitled3000.core.pane_layout import pane_parts, part_name, split_parts, with_parts

SAVED = (
    "layout2|name=editor;caption=;state=768;dir=5;layer=0;row=0;pos=0|"
    "name=plugin.demo.log;caption=Demo\\|Log;state=2099196;dir=2;layer=0;row=0;pos=0|"
    "dock_size(5,0,0)=22|dock_size(2,0,0)=180|"
)


def test_escaped_bars_stay_inside_a_part() -> None:
    parts = split_parts(SAVED)
    assert parts[2].startswith("name=plugin.demo.log;caption=Demo\\|Log;")
    assert part_name(parts[2]) == "plugin.demo.log"
    assert part_name("dock_size(5,0,0)=22") is None


def test_round_trip_of_an_absent_pane() -> None:
    kept = pane_parts(SAVED)["plugin.demo.log"]
    without = SAVED.replace(kept + "|", "")
    assert "plugin.demo" not in without
    back = with_parts(without, {"plugin.demo.log": kept})
    assert pane_parts(back)["plugin.demo.log"] == kept
    assert back.endswith("dock_size(5,0,0)=22|dock_size(2,0,0)=180|")
    assert with_parts(back, {"plugin.demo.log": kept}) == back  # present: unchanged
