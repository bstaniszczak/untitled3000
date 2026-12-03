from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import tab_layout
from untitled3000.core.session import (
    GroupState,
    Session,
    SessionStore,
    ViewState,
    WindowGeometry,
)
from untitled3000.core.textfile import TextFormat
from untitled3000.core.window_session import (
    FloatingWindowState,
    fit_geometry,
    floating_windows,
    parse_active_window,
    parse_windows,
    set_windows,
    windows_to_json,
)
from untitled3000.core.windows import MAX_GROUPS, MAX_WINDOWS


def tab(name: str, **kw: Any) -> ViewState:
    return ViewState(path=Path("/p") / name, display_name=name, **kw)


def sample() -> FloatingWindowState:
    layout = tab_layout.Split("horizontal", [0, 1], [0.3, 0.7])
    return FloatingWindowState(
        WindowGeometry(10, 20, 800, 600, True),
        [GroupState([tab("a.py"), tab("b.py")], 1), GroupState([tab("c.py")], 0)],
        layout,
        1,
    )


def test_round_trip_through_json() -> None:
    w = sample()
    data = json.loads(json.dumps(windows_to_json([w])))
    [back] = parse_windows({"windows": data})
    assert back.geometry == w.geometry
    assert [[t.path for t in g.tabs] for g in back.groups] == [
        [Path("/p/a.py"), Path("/p/b.py")],
        [Path("/p/c.py")],
    ]
    assert [g.active for g in back.groups] == [1, 0]
    assert isinstance(back.layout, tab_layout.Split)
    assert back.layout.ratios == pytest.approx([0.3, 0.7])
    assert back.active_group == 1


def test_json_format() -> None:
    d = sample().to_json()
    assert set(d) == {"x", "y", "width", "height", "maximized", "groups", "layout", "active_group"}
    assert d["layout"]["orientation"] == "horizontal"
    assert d["layout"]["children"] == [0, 1]


def test_single_group_layout() -> None:
    w = FloatingWindowState(WindowGeometry(0, 0, 100, 100), [GroupState([tab("a")])], 0)
    [back] = parse_windows({"windows": windows_to_json([w])})
    assert back.layout == 0


def test_empty_windows_not_saved() -> None:
    w = FloatingWindowState(WindowGeometry(0, 0, 100, 100), [GroupState()], 0)
    assert windows_to_json([w]) == []
    s = Session(misc={"other": 1, "windows": [1]})
    set_windows(s, [w])
    assert s.misc == {"other": 1}
    set_windows(s, [sample()])
    assert len(s.misc["windows"]) == 1
    assert len(floating_windows(s)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        None,
        42,
        "x",
        {},  # no geometry
        {"x": 0, "y": 0, "width": 0, "height": 10, "groups": [{"tabs": [{"path": "a"}]}]},
        {"x": 0, "y": 0, "width": 10, "height": 10},  # no groups
        {"x": 0, "y": 0, "width": 10, "height": 10, "groups": "nope"},
        {"x": 0, "y": 0, "width": 10, "height": 10, "groups": [{"tabs": []}]},
        {"x": 0, "y": 0, "width": 10, "height": 10, "groups": [5, None]},
    ],
)
def test_bad_window_dropped(bad: Any, caplog: pytest.LogCaptureFixture) -> None:
    good = sample().to_json()
    with caplog.at_level(logging.WARNING):
        out = parse_windows({"windows": [bad, good]})
    assert len(out) == 1
    assert caplog.records


@pytest.mark.parametrize("raw", [None, 5, "x", {"a": 1}, [], ()])
def test_windows_not_a_list(raw: Any) -> None:
    assert parse_windows({"windows": raw}) == []


def test_no_misc_or_key() -> None:
    assert parse_windows({}) == []
    assert parse_windows(None) == []


@pytest.mark.parametrize(
    "layout",
    [
        None,
        3,
        {"orientation": "x", "children": [0, 1]},
        {"orientation": "horizontal", "children": [0, 0]},
        {"orientation": "horizontal", "children": [0]},
        "nope",
    ],
)
def test_broken_layout_falls_back_to_row(layout: Any) -> None:
    d = sample().to_json()
    d["layout"] = layout
    [w] = parse_windows({"windows": [d]})
    assert tab_layout.leaves(w.layout) == [0, 1]
    assert [len(g.tabs) for g in w.groups] == [2, 1]  # no tab lost


@pytest.mark.parametrize("active", [-3, 99, "x", True, None])
def test_active_group_clamped(active: Any) -> None:
    d = sample().to_json()
    d["active_group"] = active
    [w] = parse_windows({"windows": [d]})
    assert 0 <= w.active_group <= 1


def test_window_cap() -> None:
    d = sample().to_json()
    assert len(parse_windows({"windows": [d] * (MAX_WINDOWS + 5)})) == MAX_WINDOWS


def test_geometry_maximized_default() -> None:
    d = sample().to_json()
    del d["maximized"]
    [w] = parse_windows({"windows": [d]})
    assert w.geometry.maximized is False


# -- monitor fit -----------------------------------------------------------------------------
SCREEN = (0, 0, 1920, 1040)


def test_fit_unchanged_when_visible() -> None:
    g = WindowGeometry(100, 100, 800, 600, True)
    assert fit_geometry(g, [SCREEN]) == g


def test_fit_monitor_gone() -> None:
    out = fit_geometry(WindowGeometry(3000, 200, 800, 600), [SCREEN])
    assert (out.x, out.y) == (40, 40)
    assert (out.width, out.height) == (800, 600)


def test_fit_partly_off_screen_but_reachable() -> None:
    g = WindowGeometry(1800, 500, 800, 600)  # 120 px of the title bar visible
    assert fit_geometry(g, [SCREEN]) == g


def test_fit_title_bar_above_screen() -> None:
    assert fit_geometry(WindowGeometry(100, -500, 800, 600), [SCREEN]).y == 40


def test_fit_shrinks_and_keeps_maximized() -> None:
    out = fit_geometry(WindowGeometry(-9000, 0, 5000, 4000, True), [SCREEN])
    assert (out.width, out.height) == (1920 - 80, 1040 - 80)
    assert out.maximized


def test_fit_second_monitor_used_when_present() -> None:
    g = WindowGeometry(2000, 100, 600, 400)
    assert fit_geometry(g, [SCREEN, (1920, 0, 1920, 1040)]) == g


def test_fit_no_monitors_unchanged() -> None:
    g = WindowGeometry(5, 5, 50, 50)
    assert fit_geometry(g, []) == g


# -- older builds -------------------------------------------------------------------------------
def test_old_build_recovers_buffers_of_floating_windows(tmp_path: Path) -> None:
    """Older code reads ``groups`` only; hot-exit buffers of tabs that only live in
    ``misc["windows"]`` must come back as recovered tabs (``_recover_orphans``)."""
    store = SessionStore(tmp_path)
    main = Session(groups=[GroupState([ViewState(untitled_id="m", buffer_id="m", dirty=True)])])
    fl = FloatingWindowState(
        WindowGeometry(0, 0, 400, 300),
        [GroupState([ViewState(untitled_id="f", buffer_id="f", dirty=True), tab("clean.py")])],
        0,
    )
    set_windows(main, [fl])
    fmt = TextFormat()
    store.save(main, {"m": ("main text", fmt), "f": ("float text", fmt)})

    # what the old build does: the session's views() and nothing else
    sdir = store.dir_for(None)
    loaded = store._load_session(sdir / "session.json", None)  # pyright: ignore[reportPrivateUsage]
    assert [v.buffer_id for v in loaded.views()] == ["m"]
    buffers = {"m": ("main text", fmt)}
    store._recover_orphans(loaded, sdir / "buffers", buffers)  # pyright: ignore[reportPrivateUsage]
    assert sorted(buffers) == ["f", "m"]
    assert buffers["f"][0] == "float text"
    assert "f" in [v.buffer_id for v in loaded.views()]


def test_floating_windows_survive_session_save_load(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([tab("m.py")])])
    set_windows(s, [sample()])
    store.save(s)
    loaded, _ = store.load(None)
    [w] = floating_windows(loaded)
    assert w.geometry == sample().geometry
    assert loaded.views()[0].path == Path("/p/m.py")  # the main window is unchanged


# -- active window ------------------------------------------------------------------------------
def empty_window() -> FloatingWindowState:
    return FloatingWindowState(WindowGeometry(0, 0, 100, 100), [GroupState()], 0)


def test_active_window_round_trip() -> None:
    s = Session()
    set_windows(s, [sample(), sample()], active=1)
    assert s.misc["active_window"] == 2
    assert parse_active_window(json.loads(json.dumps(s.misc))) == 1


def test_active_window_main_and_cleared() -> None:
    s = Session()
    set_windows(s, [sample()], active=None)
    assert "active_window" not in s.misc
    set_windows(s, [sample()], active=0)
    assert s.misc["active_window"] == 1
    set_windows(s, [], active=0)
    assert s.misc == {}


def test_active_window_skips_empty_windows_when_saving() -> None:
    s = Session()
    set_windows(s, [empty_window(), sample()], active=1)
    assert s.misc["active_window"] == 1  # the empty window is not saved
    set_windows(s, [sample(), empty_window()], active=1)
    assert "active_window" not in s.misc


@pytest.mark.parametrize("bad", [0, -1, None, "1", True, 1.0, 99, [], {}])
def test_active_window_bad_means_main(bad: Any) -> None:
    misc = {"windows": [sample().to_json()], "active_window": bad}
    assert parse_active_window(misc) is None


def test_active_window_absent_or_bad_misc() -> None:
    assert parse_active_window({"windows": [sample().to_json()]}) is None
    assert parse_active_window(None) is None
    assert parse_active_window({"active_window": 1}) is None  # no windows


def test_active_window_follows_dropped_window() -> None:
    misc = {"windows": [{"bad": 1}, sample().to_json()], "active_window": 2}
    assert parse_active_window(misc) == 0
    misc["active_window"] = 1  # points at the dropped one
    assert parse_active_window(misc) is None


# -- caps on save -------------------------------------------------------------------------------
def test_save_writes_at_most_max_windows() -> None:
    s = Session()
    set_windows(s, [sample() for _ in range(MAX_WINDOWS + 3)])
    assert len(s.misc["windows"]) == MAX_WINDOWS
    assert len(parse_windows(s.misc)) == MAX_WINDOWS


def test_active_window_beyond_cap_not_saved() -> None:
    s = Session()
    set_windows(s, [sample() for _ in range(MAX_WINDOWS + 3)], active=MAX_WINDOWS + 1)
    assert "active_window" not in s.misc


def test_save_writes_at_most_max_groups_per_window() -> None:
    n = MAX_GROUPS + 4
    w = FloatingWindowState(
        WindowGeometry(0, 0, 100, 100),
        [GroupState([tab(f"{i}.py")]) for i in range(n)],
        tab_layout.flat("horizontal", [], n),
        n - 1,
    )
    [back] = parse_windows({"windows": windows_to_json([w])})
    assert len(back.groups) == MAX_GROUPS
    assert tab_layout.leaves(back.layout) == list(range(MAX_GROUPS))
    assert back.active_group == MAX_GROUPS - 1


def test_huge_ratio_falls_back_to_row() -> None:
    d = sample().to_json()
    d["layout"]["ratios"] = [10**400, 1]
    [w] = parse_windows({"windows": [d]})
    assert tab_layout.leaves(w.layout) == [0, 1]
