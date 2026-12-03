"""Floating editor windows (ui/floating_window.py, F4): created / closed through the main
window, their own tabs and status bar, closing moves the tabs back without questions, an
emptied window closes, tabs of every kind move between windows (editor tabs as a new view of
the same document, documentation re-created, restored tabs built first). GUI tests (CI)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, show
from untitled3000.core.session import ViewState
from untitled3000.ui import floating_window as fw
from untitled3000.ui import tab_transfer
from untitled3000.ui.editor.page import EditorPage
from untitled3000.ui.status_bar import SB_GIT, SB_LSP, SB_POSITION


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def _file(tmp_path: Path, name: str, text: str = "alpha\n") -> Path:
    p = tmp_path / name
    p.write_bytes(text.encode())
    return p


def _floating(frame: Any, **kw: Any) -> Any:
    """A new floating window that stays the active area: the activations that showing
    windows causes arrive first (without a window manager, e.g. Xvfb, the main window's
    arrives late and would make it the active area again - new tabs would open there), then
    the window is focused, as ``tests/ui/test_editor_areas.floating`` does."""
    win = frame.create_floating_window(**kw)
    pump(lambda: False, timeout=0.2)
    frame.focus_area(win.area)
    return win


@pytest.fixture
def no_questions(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fails the test when anything asks the user (closing a floating window never does)."""
    asked: list[str] = []
    from untitled3000.ui import dialogs

    def ask(*a: Any, **k: Any) -> Any:
        asked.append(str(a[:2]))
        raise AssertionError("asked the user")

    monkeypatch.setattr(u3k.docs, "_confirm_discard", ask)
    monkeypatch.setattr(dialogs, "confirm", ask)
    return asked


def test_a_new_floating_window_is_an_editor_area_of_the_main_window(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # no repository / server here: the bridges would write their (empty) fields again
    monkeypatch.setattr(u3k.git, "active_changed", lambda: None)
    monkeypatch.setattr(u3k.lsp, "active_changed", lambda: None)
    u3k.set_git_status("main")
    u3k.set_lsp_status("pyright: ready")
    win = u3k.create_floating_window()
    area = win.area
    assert u3k.floating_windows() == [win] and u3k.areas.floating() == [area]
    assert area.host is win and area.notebook is win.notebook and area.floating
    assert u3k.areas.active is area and u3k.context_keys()["floating_window"]
    # its own status bar starts with the fields the main window shows now
    bar = area.status.bar
    assert bar is not u3k.status
    assert bar.GetStatusText(SB_GIT) == "main" and bar.GetStatusText(SB_LSP) == "pyright: ready"
    view = u3k.new_file()  # new tabs open in the window focused last
    assert area.holds(view.page) and not u3k.areas.main.holds(view.page)
    assert bar.GetStatusText(SB_POSITION) == "Line 1, Column 1"
    assert view.buffer.display_name in win.GetTitle()
    view.AddText("x")
    assert pump(lambda: win.GetTitle().count("●") == 1)  # the title follows its tab
    assert "●" not in u3k.GetTitle()  # the main window's title: its own current tab
    view.SetSavePoint()


def test_window_ids_are_never_reused_and_their_number_is_capped(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = u3k.create_floating_window()
    b = u3k.create_floating_window()
    assert (a.window_id, b.window_id) == (1, 2)
    u3k.close_floating_window(b)
    assert pump(lambda: not b)
    assert u3k.create_floating_window().window_id == 3
    with pytest.raises(ValueError):
        u3k.create_floating_window(window_id=1)  # in use
    assert u3k.create_floating_window(window_id=9).window_id == 9
    assert u3k.create_floating_window().window_id == 10
    monkeypatch.setattr("untitled3000.core.windows.MAX_WINDOWS", 4)
    assert not u3k.can_create_floating_window()
    with pytest.raises(RuntimeError):
        u3k.create_floating_window()


def test_a_new_window_is_placed_on_a_display(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    placed: list[wx.Rect] = []

    def present(win: Any, activate: bool = True) -> None:
        placed.append(win.GetRect())
        show(win)

    monkeypatch.setattr(fw, "present", present)
    u3k.create_floating_window(rect=(-100000, -100000, 500, 400))
    areas, _primary = fw.displays()
    r = placed[0]
    assert any(wx.Rect(*a).Contains(wx.Point(r.x + 10, r.y + 10)) for a in areas)
    assert fw.place((-100000, -100000, 500, 400)) != (-100000, -100000, 500, 400)
    on_screen = areas[0][0] + 50, areas[0][1] + 50, 300, 200
    assert fw.place(on_screen) == on_screen  # reachable: unchanged


def test_closing_a_floating_window_moves_its_tabs_back_without_questions(
    u3k: Any, tmp_path: Path, no_questions: list[str]
) -> None:
    main_view = u3k.new_file()
    path = _file(tmp_path, "a.txt")
    view = _open(u3k, path)
    win = _floating(u3k)
    assert tab_transfer.move(u3k, view.page, win.notebook)
    moved = u3k.find_view(path.resolve())
    assert win.area.holds(moved.page)
    moved.AddText("unsaved ")
    other = u3k.new_file()  # an untitled tab with text, in the floating window
    other.AddText("draft")
    u3k.select_view(moved)
    win.Close()  # the close button
    assert pump(lambda: not win)
    assert u3k.areas.floating() == [] and u3k.areas.active is u3k.areas.main
    pages = u3k.areas.main.pages()
    texts = [p.view.GetText() for p in pages]
    assert texts == ["", "unsaved alpha\n", "draft"]  # display order kept, nothing lost
    back = u3k.find_view(path.resolve())
    assert back.dirty and back.CanUndo() and back is not moved
    assert u3k.active_view() is back  # the floating window's current tab
    assert main_view.page in pages and not no_questions
    for p in pages:
        p.view.SetSavePoint()


def test_closing_without_moving_the_tabs_closes_them_silently(
    u3k: Any, no_questions: list[str]
) -> None:
    from untitled3000.core.events import BufferClosed

    closed: list[str] = []
    sub = u3k.app.bus.on(BufferClosed, lambda e: closed.append(e.buffer_id), owner="test")
    try:
        win = _floating(u3k)
        view = u3k.new_file()
        view.AddText("kept elsewhere")
        u3k.close_floating_window(win, move_tabs_to_main=False)
        assert win.area not in u3k.areas.all() and closed == [view.buffer.id]
        assert u3k.areas.main.pages() == [] and not no_questions
    finally:
        sub.dispose()


def test_a_floating_window_closes_once_its_last_tab_left_but_a_new_one_stays(
    u3k: Any,
) -> None:
    win = _floating(u3k)
    pump(lambda: False, timeout=0.1)
    assert win  # never had a tab: stays (a session restore fills it next)
    view = u3k.new_file()
    assert u3k.close_view(view)
    assert pump(lambda: not win)
    second = _floating(u3k)
    u3k.new_file()
    page = second.notebook.GetPage(0)
    tab_transfer.move(u3k, page, u3k.notebook)  # moved away: closes too
    assert pump(lambda: not second)
    assert len(u3k.areas.main.pages()) == 1


def test_moving_an_editor_tab_keeps_its_document_and_carets(u3k: Any, tmp_path: Path) -> None:
    path = _file(tmp_path, "b.txt", "one\ntwo\nthree\n")
    view = _open(u3k, path)
    view.set_selections([(4, 7)])
    win = _floating(u3k)
    tab_transfer.move(u3k, view.page, win.notebook)
    moved = u3k.find_view(path.resolve())
    assert moved is not view and win.area.holds(moved.page)
    assert moved.selections() == [(4, 7)]
    assert u3k.active_view() is moved and u3k.areas.active is win.area
    tab_transfer.move(u3k, moved.page, u3k.notebook)  # and back
    back = u3k.find_view(path.resolve())
    assert u3k.areas.main.holds(back.page) and back.selections() == [(4, 7)]


def test_opening_a_file_shown_in_a_floating_window_shows_that_tab(u3k: Any, tmp_path: Path) -> None:
    path = _file(tmp_path, "c.txt")
    view = _open(u3k, path)
    win = _floating(u3k)
    tab_transfer.move(u3k, view.page, win.notebook)
    moved = u3k.find_view(path.resolve())
    u3k.focus_area(u3k.areas.main)
    u3k.open_file(path)  # never a second tab of the same file
    assert pump(lambda: u3k.areas.active is win.area)
    assert u3k.views() == [moved] and u3k.active_view() is moved


def test_a_restored_tab_is_built_before_it_moves(u3k: Any, tmp_path: Path) -> None:
    path = _file(tmp_path, "d.txt", "restored\n")
    u3k.new_file()  # the current tab: the placeholder is not shown (not built yet)
    ph = u3k.lazy.add(ViewState(path=path.resolve(), display_name=path.name))
    win = u3k.create_floating_window()
    assert tab_transfer.move(u3k, ph, win.notebook)
    assert pump(lambda: u3k.find_view(path.resolve()) is not None)
    view = u3k.find_view(path.resolve())
    assert pump(lambda: win.area.holds(view.page))
    assert view.GetText() == "restored\n" and u3k.lazy.placeholders() == []


def test_the_documentation_tab_is_recreated_with_its_history(u3k: Any, tmp_path: Path) -> None:
    from untitled3000.ui.docs_viewer import DocsPage

    first = _file(tmp_path, "first.md", "# First\n")
    second = _file(tmp_path, "second.md", "# Second\n")
    u3k.open_docs(first)
    page = u3k.notebook.GetCurrentPage()
    assert isinstance(page, DocsPage)
    page.navigate(second, text="# What's new\n")
    win = u3k.create_floating_window()
    new = tab_transfer.transfer(u3k, page, win.notebook)
    assert isinstance(new, DocsPage) and win.area.holds(new)
    assert pump(lambda: not page)  # the old page (its web view) is gone
    assert new.current == (second, "") and new.shown_text == "# What's new\n"
    new.go_back()
    assert new.current == (first, "")
    assert win.notebook.GetPageText(0) == "Docs: first"


def test_a_claude_change_proposal_does_not_move(u3k: Any) -> None:
    page = wx.Panel(u3k.notebook)
    u3k.notebook.AddPage(page, "Claude: a.py", select=True)
    win = u3k.create_floating_window()
    assert not tab_transfer.movable(page)
    assert not tab_transfer.move(u3k, page, win.notebook)
    assert u3k.areas.main.holds(page)


def test_a_key_typed_in_a_floating_windows_editor_reaches_the_key_map_once(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key starts at the editor (as a key typed there) and goes up wx's parent chain:
    the floating window's handler runs the command, the main window's skips it."""
    win = _floating(u3k)
    view = u3k.new_file()
    assert win.area.holds(view.page)
    fed: list[str] = []
    real = u3k.resolver.feed

    def feed(key: str, keys: Any) -> Any:
        fed.append(key)
        return real(key, keys)

    monkeypatch.setattr(u3k.resolver, "feed", feed)
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(ord("N"))
    evt.SetControlDown(True)
    evt.SetEventObject(view)
    view.GetEventHandler().ProcessEvent(evt)
    assert fed == ["ctrl+n"]
    assert pump(lambda: win.notebook.GetPageCount() == 2)  # file.new in that window, once
    assert u3k.notebook.GetPageCount() == 0


def _has_keyboard(win: Any) -> bool:
    """``win`` gets the keys typed now. On Windows ``IsActive`` is per thread: the system's
    foreground window (another program, another test process) may be a different one, and
    synthetic keys would go there."""
    if not win.IsActive():
        return False
    if sys.platform == "win32":
        import ctypes

        return ctypes.windll.user32.GetForegroundWindow() == win.GetHandle()
    return True


@pytest.mark.gui_focus
def test_keys_typed_for_real_into_a_floating_window(u3k: Any) -> None:
    """Real keyboard input (``wx.UIActionSimulator``) into a floating window's editor:
    text arrives once, a shortcut runs its command once, in that window."""
    win = _floating(u3k)
    view = u3k.new_file()
    win.Show()
    win.Raise()
    view.SetFocus()
    if not pump(lambda: _has_keyboard(win) and wx.Window.FindFocus() is view, timeout=3):
        pytest.skip("the floating window did not get the keyboard focus")
    sim = wx.UIActionSimulator()
    sim.Text(b"ab")  # pyright: ignore[reportArgumentType]  (bytes at runtime)
    if not pump(lambda: view.GetText() == "ab") and not _has_keyboard(win):
        pytest.skip("another window took the keyboard focus while typing")
    assert view.GetText() == "ab"
    sim.Char(ord("N"), wx.MOD_CONTROL)
    assert pump(lambda: win.notebook.GetPageCount() == 2)
    pump(lambda: False, timeout=0.3)
    assert win.notebook.GetPageCount() == 2 and u3k.notebook.GetPageCount() == 0
    view.SetSavePoint()


def test_new_tab_pages_are_editor_pages_of_the_floating_window(u3k: Any) -> None:
    win = _floating(u3k)
    view = u3k.new_file()
    assert isinstance(view.page, EditorPage) and view.page.frame is u3k
    assert win.notebook.drag_router is u3k.tab_drag  # tabs can be dragged out of it


def test_tab_commands_move_the_clicked_tab_to_a_new_window_and_back(
    u3k: Any, tmp_path: Path
) -> None:
    from untitled3000.ui import tab_ops

    path = _file(tmp_path, "e.txt")
    view = _open(u3k, path)
    other = u3k.new_file()  # the active tab; the menu was opened on view's tab
    ctx = u3k.command_context("context_menu", view.page)
    reg = u3k.app.registry
    assert reg.is_available(reg.get("tab.move_to_new_window"), ctx)
    assert not reg.is_available(reg.get("tab.move_to_main_window"), ctx)
    assert u3k.run_command("tab.move_to_new_window", None, "context_menu", target=view.page)
    assert pump(lambda: len(u3k.floating_windows()) == 1)
    win = u3k.floating_windows()[0]
    moved = u3k.find_view(path.resolve())
    assert win.area.holds(moved.page) and u3k.areas.main.holds(other.page)
    assert u3k.areas.active is win.area and u3k.active_view() is moved
    # the only tab of a floating window: not into yet another window
    assert not tab_ops.can_move(u3k, "new_window", None, moved.page)
    assert tab_ops.can_move(u3k, "main_window", None, moved.page)
    assert u3k.run_command("tab.move_to_main_window")  # the active tab (palette, keys)
    back = u3k.find_view(path.resolve())
    assert u3k.areas.main.holds(back.page)
    assert pump(lambda: not win)  # emptied: closed


def test_the_tab_menu_has_the_move_entries(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.ui import tab_ops

    labels: dict[str, bool] = {}

    def popup(self: Any, menu: wx.Menu, *a: Any) -> bool:
        for item in menu.GetMenuItems():
            if not item.IsSeparator():
                labels[item.GetItemLabelText()] = item.IsEnabled()
        return True

    monkeypatch.setattr(wx.Frame, "PopupMenu", popup)
    view = u3k.new_file()
    tab_ops.show_tab_menu(u3k, view.page)
    assert labels["Move to New Window"] is True  # the only tab of the main window may go
    assert labels["Move to Main Window"] is False


def test_the_find_panel_opens_in_the_window_the_user_works_in(u3k: Any) -> None:
    panel = u3k.find_panel
    main_view = u3k.new_file()
    main_view.AddText("needle in main")
    win = _floating(u3k)
    view = u3k.new_file()
    view.AddText("a needle here")
    assert u3k.run_command("find.show")
    assert panel.GetParent() is win.panel and panel.IsShown()
    panel.find_text.SetValue("needle")
    assert pump(lambda: panel.matches != [])
    assert panel.get_view() is view  # it searches the floating window's editor
    u3k.focus_area(u3k.areas.main)
    assert u3k.run_command("find.show")
    assert panel.GetParent() is u3k.center  # follows to the main window
    u3k.focus_area(win.area)
    assert u3k.run_command("find.show")
    assert panel.GetParent() is win.panel
    u3k.close_floating_window(win)
    assert panel and panel.GetParent() is u3k.center and not panel.IsShown()
    for v in u3k.views():
        v.SetSavePoint()


def test_the_session_steps_calls(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the session step (F5) relies on: a ``wx.Rect`` that is on a display is used as
    given; a hidden (parked) window is never closed for being empty; a window whose area
    was removed (parked) can still be taken down; shown again, its title and status bar
    catch up."""
    from untitled3000.ui.editor_area import area_of

    placed: list[wx.Rect] = []

    def present(win: Any, activate: bool = True) -> None:
        placed.append(win.GetRect())
        show(win)

    monkeypatch.setattr(fw, "present", present)
    areas, _primary = fw.displays()
    x, y = areas[0][0] + 30, areas[0][1] + 40
    win = _floating(u3k, rect=wx.Rect(x, y, 640, 480))
    assert placed[0] == wx.Rect(x, y, 640, 480) and area_of(win) is win.area
    view = u3k.new_file()
    # its last tab leaves, and in the same turn it is parked (hidden, area removed)
    tab_transfer.transfer(u3k, view.page, u3k.notebook, select=False)
    win.Hide()
    u3k.remove_area(win.area)
    pump(lambda: False, timeout=0.1)
    assert win and not win.notebook.GetPageCount()  # not closed: hidden, not registered
    u3k.close_floating_window(win, move_tabs_to_main=False)
    assert pump(lambda: not win)
    # a parked window with a tab: shown again, title and status fields are current
    # no repository here: the git bridge would write its (empty) branch field again
    monkeypatch.setattr(u3k.git, "active_changed", lambda: None)
    monkeypatch.setattr(u3k.git, "update_status", lambda: None)
    other = _floating(u3k)
    tab = u3k.new_file()
    other.Hide()
    u3k.remove_area(other.area)
    u3k.set_git_status("feature")  # while parked: its bar is not written
    tab.AddText("x")  # dirty while parked
    u3k.add_area(other.area)
    other.ShowWithoutActivating()
    assert pump(lambda: "●" in other.GetTitle())
    assert other.area.status.bar.GetStatusText(SB_GIT) == "feature"
    tab.SetSavePoint()


def test_a_restored_window_does_not_take_the_focus(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[bool] = []

    def present(win: Any, activate: bool = True) -> None:
        shown.append(activate)
        show(win)

    monkeypatch.setattr(fw, "present", present)
    main_view = u3k.new_file()
    win = u3k.create_floating_window(activate=False)
    assert shown == [False]
    assert u3k.areas.active is u3k.areas.main and u3k.active_view() is main_view
    assert not u3k.context_keys()["floating_window"]
    other = u3k.create_floating_window()  # the default: shown in front, the active area
    assert shown == [False, True] and u3k.areas.active is other.area
    assert win.area in u3k.areas.floating()


def test_a_tab_that_cannot_move_back_keeps_the_window_open(
    u3k: Any, monkeypatch: pytest.MonkeyPatch, no_questions: list[str]
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(u3k, "show_error", errors.append)
    win = _floating(u3k)
    a = u3k.new_file()
    a.AddText("first")
    b = u3k.new_file()
    b.AddText("second")
    real = tab_transfer.transfer

    def broken(frame: Any, page: Any, target: Any, **kw: Any) -> Any:
        if page is b.page:
            raise RuntimeError("boom")
        return real(frame, page, target, **kw)

    monkeypatch.setattr(tab_transfer, "transfer", broken)
    assert not u3k.close_floating_window(win)
    assert win and not win.closing and win.area in u3k.areas.floating()
    assert [p.view for p in win.area.pages()] == [b] and b.GetText() == "second"
    assert errors and "could not be moved" in errors[0]
    assert [p.view.GetText() for p in u3k.areas.main.pages()] == ["first"]
    monkeypatch.setattr(tab_transfer, "transfer", real)
    win.Close()  # works again once the tab can move
    assert pump(lambda: not win)
    assert sorted(p.view.GetText() for p in u3k.areas.main.pages()) == ["first", "second"]
    for p in u3k.areas.main.pages():
        p.view.SetSavePoint()


def test_a_parked_windows_tabs_never_go_to_the_shown_project(u3k: Any) -> None:
    win = _floating(u3k)
    view = u3k.new_file()
    view.AddText("parked text")
    win.Hide()
    u3k.remove_area(win.area)  # parked
    assert not u3k.close_floating_window(win)  # would move them into another project
    assert win and win.area.holds(view.page) and u3k.areas.main.pages() == []
    assert u3k.close_floating_window(win, move_tabs_to_main=False)  # the caller kept them
    assert pump(lambda: not win)


def test_a_restored_tab_moved_twice_before_it_is_built_moves_once(u3k: Any, tmp_path: Path) -> None:
    path = _file(tmp_path, "twice.txt", "restored twice\n")
    u3k.new_file()
    ph = u3k.lazy.add(ViewState(path=path.resolve(), display_name=path.name))
    first = u3k.create_floating_window()
    second = u3k.create_floating_window()
    assert tab_transfer.move(u3k, ph, first.notebook)  # e.g. a drag ...
    assert tab_transfer.move(u3k, ph, second.notebook)  # ... and the menu, quickly
    assert pump(lambda: first.notebook.GetPageCount() == 1)
    pump(lambda: False, timeout=0.2)
    views = [v for v in u3k.views() if v.buffer.path == path.resolve()]
    assert len(views) == 1 and views[0].GetText() == "restored twice\n"
    assert first.area.holds(views[0].page) and second.notebook.GetPageCount() == 0


def test_a_failed_move_to_a_new_window_leaves_no_empty_window(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(u3k, "show_error", errors.append)
    view = u3k.new_file()

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(tab_transfer, "_move_editor", broken)
    assert u3k.run_command("tab.move_to_new_window")
    assert pump(lambda: bool(errors))
    pump(lambda: False, timeout=0.1)
    assert u3k.floating_windows() == [] and u3k.areas.main.holds(view.page)


def test_a_failed_move_to_a_new_group_leaves_no_empty_group(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = u3k.new_file()
    win = _floating(u3k)
    u3k.new_file()

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(tab_transfer, "_move_editor", broken)
    gid = win.notebook.group_ids()[0]
    with pytest.raises(RuntimeError):
        tab_transfer.transfer(u3k, view.page, win.notebook, group=gid, side="right")
    assert win.notebook.group_count() == 1 and u3k.areas.main.holds(view.page)


def test_the_documentation_tab_in_a_floating_window_is_shown_there(
    u3k: Any, tmp_path: Path
) -> None:
    from untitled3000.ui.docs_viewer import DocsPage

    first = _file(tmp_path, "one.md", "# One\n")
    second = _file(tmp_path, "two.md", "# Two\n")
    u3k.open_docs(first)
    page = u3k.notebook.GetCurrentPage()
    win = u3k.create_floating_window()
    new = tab_transfer.transfer(u3k, page, win.notebook)
    assert isinstance(new, DocsPage)
    u3k.focus_area(u3k.areas.main)
    u3k.open_docs(second)  # reused where it is, that window becomes the active one
    assert u3k.areas.active is win.area and new.current == (second, "")
