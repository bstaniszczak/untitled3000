"""The editor areas of a window (ui/editor_area.py, F3 of the floating windows): the window's
tab helpers cover every area, the active area is the one focused last, new tabs open there.
A floating area here is a bare child frame with its own tabs (the real floating window comes
later). GUI tests (they run on CI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from tests.ui.conftest import pump, show
from untitled3000.ui.editor.move import move_view
from untitled3000.ui.editor_area import EditorArea, area_of
from untitled3000.ui.tabs import EditorTabs


def floating(frame: Any) -> EditorArea:
    """A floating area of ``frame``: a child frame with its own tabs."""
    host = wx.Frame(frame, title="floating", size=(600, 400))
    nb = EditorTabs(host, frame.app.dispatcher)
    area = EditorArea(frame, host, nb, window_id=len(frame.areas.all()))
    frame.add_area(area)
    show(host)
    return area


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def test_helpers_cover_the_tabs_of_every_area(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(b"alpha\n")
    other = u3k.new_file()
    view = _open(u3k, p)
    area = floating(u3k)
    moved = move_view(view, area.notebook)
    assert area_of(area.notebook) is area and area_of(u3k.notebook) is u3k.areas.main
    assert moved in u3k.views() and other in u3k.views()
    assert u3k.find_view(p.resolve()) is moved
    assert u3k.area_of_view(moved) is area and u3k.area_of_view(other) is u3k.areas.main
    assert u3k.page_index(moved) == 0  # in its own area's tabs
    moved.AddText("x")
    assert area.notebook.GetPageText(0).endswith("●")  # its title is kept up to date
    moved.SetSavePoint()


def test_the_active_area_is_the_one_focused_last(u3k: Any) -> None:
    main_view = u3k.new_file()
    area = floating(u3k)
    assert u3k.areas.active is u3k.areas.main
    u3k.focus_area(area)
    floating_view = u3k.new_file()  # new tabs open in the active area
    assert area.holds(floating_view.page) and not u3k.areas.main.holds(floating_view.page)
    assert u3k.active_view() is floating_view and u3k.active_notebook() is area.notebook
    u3k.focus_area(u3k.areas.main)
    assert u3k.active_view() is main_view
    u3k.focus_area(area)
    area.host.Destroy()
    assert pump(lambda: not area.host)
    assert u3k.areas.active is u3k.areas.main  # a closed area is skipped
    assert u3k.areas.all() == [u3k.areas.main]


def test_closing_and_selecting_tabs_of_a_floating_area(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "b.txt"
    p.write_bytes(b"beta\n")
    area = floating(u3k)
    u3k.focus_area(area)
    first = _open(u3k, p)
    second = u3k.new_file()
    assert area.notebook.GetPageCount() == 2
    u3k.select_view(first)
    assert area.active_view() is first
    assert u3k.close_view(first)
    assert area.notebook.GetPageCount() == 1 and u3k.find_view(p.resolve()) is None
    assert u3k.page_index(second) == 0


def test_tab_and_group_commands_act_on_the_active_area(u3k: Any) -> None:
    main_view = u3k.new_file()
    area = floating(u3k)
    u3k.focus_area(area)
    a = u3k.new_file()
    b = u3k.new_file()
    assert area.active_view() is b
    assert u3k.run_command("view.next_tab")
    assert area.active_view() is a and u3k.areas.main.active_view() is main_view
    assert u3k.run_command("view.select_tab", {"index": -1})
    assert area.active_view() is b
    assert u3k.run_command("view.split_right")
    assert area.notebook.group_count() == 2 and u3k.notebook.group_count() == 1
    assert u3k.run_command("view.focus_group", {"group": 0})
    assert area.active_view() is a
    assert u3k.run_command("view.unsplit_all")
    assert area.notebook.group_count() == 1


def test_tab_menu_commands_act_on_the_clicked_tab_of_any_area(u3k: Any) -> None:
    main_view = u3k.new_file()
    area = floating(u3k)
    u3k.focus_area(area)
    a = u3k.new_file()
    b = u3k.new_file()
    c = u3k.new_file()
    u3k.focus_area(u3k.areas.main)  # the main window is active; the menu was on b
    assert u3k.run_command("tab.close_right", None, "context_menu", target=b.page)
    assert [p.view for p in area.pages()] == [a, b]
    assert all(v is not c for v in u3k.views())
    assert u3k.run_command("tab.close_others", None, "context_menu", target=b.page)
    assert [p.view for p in area.pages()] == [b] and u3k.views()[0] is main_view
    page = b.page
    assert u3k.run_command("tab.close", None, "context_menu", target=page)
    assert area.notebook.GetPageCount() == 0
    # the tab is gone meanwhile: the late menu command does nothing
    assert u3k.run_command("tab.close", None, "context_menu", target=page)
    assert u3k.views() == [main_view]


def test_the_active_area_drives_the_context_and_the_active_editor(u3k: Any) -> None:
    from untitled3000.core.events import ActiveViewChanged

    main_view = u3k.new_file()
    area = floating(u3k)
    seen: list[Any] = []
    sub = u3k.app.bus.on(ActiveViewChanged, lambda e: seen.append(e.buffer_id), owner="test")
    try:
        u3k.focus_area(area)
        assert seen == [None]  # the floating area has no tab yet
        assert u3k.context_keys()["floating_window"] is True
        assert not u3k.context_keys()["has_open_views"]
        view = u3k.new_file()
        assert u3k.command_context().view is view
        u3k.focus_area(u3k.areas.main)
        assert seen[-1] == main_view.buffer.id
        keys = u3k.context_keys()
        assert keys["floating_window"] is False and keys["has_open_views"]
        u3k.focus_view(view)  # focusing a tab of the other area activates that area
        assert u3k.areas.active is area and u3k.active_view() is view
        u3k.remove_area(area)
        assert u3k.areas.active is u3k.areas.main and seen[-1] == main_view.buffer.id
    finally:
        sub.dispose()
