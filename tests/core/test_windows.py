from __future__ import annotations

import pytest

from untitled3000.core import tab_layout
from untitled3000.core.windows import MAIN, MAX_GROUPS, MAX_WINDOWS, Move, Windows


def opened(w: Windows, tabs: list[int] | None = None) -> int:
    wid = w.open_window(tabs)
    assert wid is not None
    return wid


def make() -> Windows:
    w = Windows()
    for t in (1, 2, 3):
        w.add_tab(t, 0)
    return w


def test_main_exists_and_is_active() -> None:
    w = Windows()
    assert w.mru() == [MAIN]
    assert w.active_window == MAIN
    assert w.floating() == []
    assert w.main.group_ids() == [0]


def test_open_window_moves_tabs_and_focuses() -> None:
    w = make()
    wid = opened(w, [2])
    assert wid == 1
    assert w.active_window == wid
    assert w.main.tabs == {0: [1, 3]}
    gid = w.areas[wid].active_group
    assert gid != 0
    assert w.areas[wid].tabs == {gid: [2]}
    assert w.window_of_tab(2) == wid
    assert w.window_of_tab(1) == MAIN
    assert w.window_of_group(gid) == wid
    assert opened(w) == 2


def test_window_ids_not_reused_after_close() -> None:
    w = Windows()
    a = opened(w)
    w.close_window(a)
    assert opened(w) == a + 1


def test_mru_order() -> None:
    w = Windows()
    a, b = opened(w), opened(w)
    assert w.mru() == [b, a, MAIN]
    w.focus(MAIN)
    assert w.mru() == [MAIN, b, a]
    w.focus(99)  # unknown: ignored
    assert w.mru() == [MAIN, b, a]
    w.focus_group(w.areas[a].active_group)
    assert w.active_window == a


def test_close_window_moves_tabs_to_main_active_group_in_order() -> None:
    w = make()
    g1 = w.split_group(0, "right")
    assert g1 is not None
    w.main.active_group = g1  # tabs of a closed window land in the active group
    wid = opened(w, [1, 2])
    fg = w.areas[wid].active_group
    side = w.split_group(fg, "bottom")
    assert side is not None
    w.add_tab(9, side)
    w.add_tab(8, side)
    moves = w.close_window(wid)
    assert moves == [
        Move(1, fg, g1, 0),
        Move(2, fg, g1, 1),
        Move(9, side, g1, 2),
        Move(8, side, g1, 3),
    ]
    assert w.main.tabs[g1] == [1, 2, 9, 8]
    assert wid not in w.areas
    assert w.mru() == [MAIN]


def test_close_window_appends_after_existing_tabs() -> None:
    w = make()
    wid = opened(w, [1])
    w.close_window(wid)
    assert w.main.tabs[0] == [2, 3, 1]


def test_close_window_next_active_is_previous_area() -> None:
    w = Windows()
    a, b = opened(w), opened(w)
    w.focus(a)
    w.close_window(a)
    assert w.active_window == b


def test_close_main_or_unknown_is_noop() -> None:
    w = make()
    assert w.close_window(MAIN) == []
    assert w.close_window(5) == []
    assert w.main.tabs == {0: [1, 2, 3]}


def test_close_empty_window() -> None:
    w = Windows()
    wid = opened(w)
    assert w.close_window(wid) == []
    assert w.floating() == []


def test_tab_missing_from_layout_is_not_lost() -> None:
    w = make()
    wid = opened(w, [1])
    w.areas[wid].tabs[77] = [5]  # a group that is not in the layout (inconsistent state)
    moves = w.close_window(wid)
    assert [m.tab for m in moves] == [1, 5]


def test_move_tab_between_windows_with_index() -> None:
    w = make()
    wid = opened(w, [3])
    fg = w.areas[wid].active_group
    assert w.move_tab(1, fg, 0) == Move(1, 0, fg, 0)
    assert w.areas[wid].tabs[fg] == [1, 3]
    assert w.move_tab(1, 0, 99) == Move(1, fg, 0, 1)  # clamped
    assert w.move_tab(42, 0) is None
    assert w.move_tab(2, 123) is None
    assert w.main.tabs[0] == [2, 1]


def test_remove_tab() -> None:
    w = make()
    w.remove_tab(2)
    w.remove_tab(2)
    assert w.main.tabs[0] == [1, 3]


def test_add_tab_unknown_group() -> None:
    with pytest.raises(KeyError):
        Windows().add_tab(1, 9)


def test_add_tab_already_in_a_group() -> None:
    w = make()
    wid = w.open_window()
    assert wid is not None
    with pytest.raises(ValueError):
        w.add_tab(1, w.areas[wid].active_group)
    assert w.main.tabs[0] == [1, 2, 3]


def group_ids(w: Windows) -> set[int]:
    return {g for a in w.areas.values() for g in a.tabs}


def test_group_ids_never_reused() -> None:
    w = Windows()
    a = w.open_window()
    assert a is not None
    ga = w.areas[a].active_group
    w.close_window(a)
    b = w.open_window()
    assert b is not None
    assert w.areas[b].active_group not in {0, ga}
    g = w.split_group(0, "right")
    assert g is not None
    w.remove_group(g)
    g2 = w.split_group(0, "right")
    assert g2 is not None
    assert g2 not in {0, ga, w.areas[b].active_group, g}


def test_window_cap() -> None:
    w = Windows()
    for _ in range(MAX_WINDOWS):
        assert w.open_window() is not None
    assert not w.can_open_window()
    assert w.open_window() is None
    assert len(w.floating()) == MAX_WINDOWS
    w.close_window(w.floating()[0])
    assert w.open_window() is not None


def test_group_cap() -> None:
    w = Windows()
    for _ in range(MAX_GROUPS - 1):
        assert w.split_group(0, "right") is not None
    assert not w.can_split(0)
    assert w.split_group(0, "right") is None
    assert len(w.main.tabs) == MAX_GROUPS
    assert not w.can_split(999)


def test_split_and_remove_group() -> None:
    w = make()
    g = w.split_group(0, "right")
    assert g is not None
    assert isinstance(w.main.layout, tab_layout.Split)
    assert w.main.group_ids() == [0, g]
    w.add_tab(7, g)
    moves = w.remove_group(g)
    assert moves == [Move(7, g, 0, 3)]
    assert w.main.layout == 0
    assert w.main.tabs == {0: [1, 2, 3, 7]}
    assert w.remove_group(0) == []  # the last group stays
    assert w.split_group(55, "left") is None


def test_remove_group_updates_active() -> None:
    w = Windows()
    g = w.split_group(0, "bottom")
    assert g is not None
    w.focus_group(g)
    assert w.main.active_group == g
    w.remove_group(g)
    assert w.main.active_group == 0


def test_group_ids_unique_across_windows() -> None:
    w = Windows()
    a = opened(w)
    s = w.split_group(w.areas[a].active_group, "right")
    b = opened(w)
    ids = [g for area in w.areas.values() for g in area.tabs]
    assert len(ids) == len(set(ids)) == 4
    assert s is not None
    assert a != b
