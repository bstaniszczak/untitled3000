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
from untitled3000.ui.status_bar import SB_GIT, SB_MESSAGE, SB_POSITION, StatusBarController
from untitled3000.ui.tabs import EditorTabs


def floating(frame: Any) -> EditorArea:
    """A floating area of ``frame``: a child frame with its own tabs."""
    host = wx.Frame(frame, title="floating", size=(600, 400))
    nb = EditorTabs(host, frame.app.dispatcher)
    area = EditorArea(frame, host, nb, window_id=len(frame.areas.all()))
    area.status = StatusBarController(frame, area)  # its own status bar
    frame.add_area(area)
    show(host)
    # the activations that showing windows causes arrive now, not in the middle of a test
    # (without a window manager, e.g. Xvfb, the main window gets one late): a test that
    # focuses an area afterwards keeps it focused
    pump(lambda: False, timeout=0.2)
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
    # the tab is gone meanwhile: the late menu command is not available, nothing closes
    assert not u3k.run_command("tab.close", None, "context_menu", target=page)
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


def test_each_area_has_its_status_bar(u3k: Any) -> None:
    main_view = u3k.new_file()
    main_view.AddText("ab")
    assert pump(lambda: u3k.status.GetStatusText(SB_POSITION) == "Line 1, Column 3")
    area = floating(u3k)
    u3k.focus_area(area)
    view = u3k.new_file()
    bar, main_bar = area.status.bar, u3k.status
    assert area.status is not u3k.status_ctl and len(u3k.status_bars()) == 2
    assert bar.GetStatusText(SB_POSITION) == "Line 1, Column 1"  # its own current tab
    assert pump(lambda: main_bar.GetStatusText(SB_POSITION) == "Line 1, Column 3")
    u3k.set_status_message("hello")  # messages: where the user works
    assert bar.GetStatusText(SB_MESSAGE) == "hello"
    assert main_bar.GetStatusText(SB_MESSAGE) != "hello"
    u3k.set_git_status("main")  # the branch: every bar
    assert bar.GetStatusText(SB_GIT) == main_bar.GetStatusText(SB_GIT) == "main"
    view.AddText("xyz")
    assert pump(lambda: bar.GetStatusText(SB_POSITION) == "Line 1, Column 4")
    assert main_bar.GetStatusText(SB_POSITION) == "Line 1, Column 3"
    u3k.focus_area(u3k.areas.main)
    u3k.set_status_message("back")
    assert main_bar.GetStatusText(SB_MESSAGE) == "back" and bar.GetStatusText(SB_MESSAGE) == "hello"
    view.SetSavePoint()
    main_view.SetSavePoint()


def test_dialogs_quick_panel_and_completion_open_over_the_active_area(u3k: Any) -> None:
    from untitled3000.ui import dialogs

    main_view = u3k.new_file()
    area = floating(u3k)
    assert u3k.dialog_parent() is u3k and dialogs.owner(u3k) is u3k
    u3k.focus_area(area)
    view = u3k.new_file()
    assert u3k.dialog_parent() is area.host and dialogs.owner(u3k) is area.host
    assert dialogs.owner(None) is None
    assert u3k.quick_panel().anchor is area.host
    features = u3k.lsp.features
    assert features.popup(view).GetParent() is area.host  # never behind the floating window
    assert features.popup(main_view).GetParent() is u3k
    u3k.focus_area(u3k.areas.main)
    assert u3k.quick_panel().anchor is u3k


def test_keys_pressed_in_a_floating_window_run_its_commands(u3k: Any) -> None:
    before = u3k.notebook.GetPageCount()
    area = floating(u3k)
    u3k.focus_area(area)
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(ord("N"))
    evt.SetControlDown(True)
    evt.SetEventObject(area.host)  # pressed in the floating window
    area.host.ProcessEvent(evt)  # the host has the main window's key handler
    assert pump(lambda: area.notebook.GetPageCount() == 1)  # file.new, in that area, once
    assert u3k.notebook.GetPageCount() == before


def test_switching_the_active_area_updates_the_bridges(u3k: Any) -> None:
    u3k.new_file()
    area = floating(u3k)
    calls: list[str] = []
    u3k.git.active_changed = lambda: calls.append("git")
    u3k.lsp.active_changed = lambda: calls.append("lsp")
    u3k.forge.active_changed = lambda: calls.append("forge")
    u3k.focus_area(area)
    assert sorted(calls) == ["forge", "git", "lsp"]
    calls.clear()
    u3k.focus_area(area)  # already active: nothing to do
    assert calls == []


def test_removing_an_active_area_whose_window_is_closing_refreshes(u3k: Any) -> None:
    u3k.new_file()
    area = floating(u3k)
    u3k.focus_area(area)
    calls: list[str] = []
    u3k.lsp.active_changed = lambda: calls.append("lsp")
    area.host.Destroy()  # being deleted: no longer "alive", still the last focused
    u3k.remove_area(area)
    assert calls == ["lsp"]  # the main area's tab is the active editor again
    assert u3k.areas.active is u3k.areas.main


def test_a_removed_area_no_longer_routes_keys_or_activation(u3k: Any) -> None:
    before = u3k.notebook.GetPageCount()
    area = floating(u3k)
    u3k.remove_area(area)
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(ord("N"))
    evt.SetControlDown(True)
    evt.SetEventObject(area.host)  # pressed in the removed area's window
    area.host.ProcessEvent(evt)  # wx passes it on to the main window: ignored there too
    activate = wx.ActivateEvent(wx.wxEVT_ACTIVATE, True)
    activate.SetEventObject(area.host)
    area.host.ProcessEvent(activate)
    pump(lambda: False, timeout=0.2)
    assert u3k.notebook.GetPageCount() == before and area.notebook.GetPageCount() == 0
    assert u3k.areas.active is u3k.areas.main


def test_tab_menu_commands_check_the_clicked_tab_not_the_active_one(
    u3k: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    copied: list[str] = []
    from untitled3000.ui import tab_ops

    monkeypatch.setattr(tab_ops, "copy", lambda frame, kind, index, page: copied.append(kind))
    p = tmp_path / "c.txt"
    p.write_bytes(b"c\n")
    with_file = _open(u3k, p)
    untitled = u3k.new_file()  # the active tab has no file
    assert u3k.active_view() is untitled
    assert u3k.run_command("tab.copy_path", None, "context_menu", target=with_file.page)
    assert copied == ["path"]
    assert not u3k.run_command("tab.copy_path", None, "context_menu", target=untitled.page)
    assert copied == ["path"]


def _activate(win: Any, active: bool) -> None:
    evt = wx.ActivateEvent(wx.wxEVT_ACTIVATE, active)
    evt.SetEventObject(win)
    win.ProcessEvent(evt)


def test_coming_back_from_another_app_rechecks_but_switching_windows_does_not(
    u3k: Any, monkeypatch: Any
) -> None:
    area = floating(u3k)
    polls: list[str] = []
    monkeypatch.setattr(u3k.app.watcher, "poll_all_now", lambda: polls.append("poll"))
    monkeypatch.setattr(u3k.git, "activated", lambda active: polls.append("git"))
    monkeypatch.setattr(u3k.forge, "activated", lambda active: polls.append("forge"))
    ours_active = True
    monkeypatch.setattr(u3k, "is_active", lambda: ours_active)
    u3k._away = True
    _activate(u3k, True)  # back from another app
    assert polls == ["poll", "git", "forge"]
    polls.clear()
    _activate(u3k, False)  # the focus moves to the floating window: still ours
    pump(lambda: False, timeout=0.1)
    _activate(area.host, True)
    assert polls == [] and u3k.areas.active is area
    ours_active = False
    _activate(area.host, False)  # to another app
    pump(lambda: False, timeout=0.1)
    _activate(u3k, True)
    assert polls == ["poll", "git", "forge"] and u3k.areas.active is u3k.areas.main


def test_a_key_of_a_floating_window_reaches_the_key_map_once(u3k: Any, monkeypatch: Any) -> None:
    area = floating(u3k)
    fed: list[str] = []
    real = u3k.resolver.feed

    def feed(key: str, keys: Any) -> Any:
        fed.append(key)
        return real(key, keys)

    monkeypatch.setattr(u3k.resolver, "feed", feed)
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(wx.WXK_F20)  # not bound: the host's handler skips it, wx passes it upwards
    evt.SetEventObject(area.host)
    area.host.ProcessEvent(evt)
    assert len(fed) == 1  # not fed again by the main window's handler
    main = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    main.SetKeyCode(wx.WXK_F20)
    main.SetEventObject(u3k)
    u3k.ProcessEvent(main)  # a key of the main window itself
    assert len(fed) == 2
