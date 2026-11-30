"""The editor tabs (ui/tabs.py): our own tab bar and tab groups instead of AuiNotebook —
drawing, mouse (select, close button, middle / right click, drag), splits and their
session layout, overflow, lazy tabs and warm workspaces."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, wait_project, wait_tabs
from untitled3000.core.paths import normalize_path
from untitled3000.core.session import GroupState, LayoutState, Session, SidebarState, ViewState
from untitled3000.ui import tab_ops
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.lazy_tabs import TabPlaceholder
from untitled3000.ui.main_frame import DIRTY_MARK
from untitled3000.ui.tabs import EditorTabs, TabBar
from untitled3000.ui.workspace import capture


def _untitled(u3k: Any, n: int) -> list[Any]:
    views = [u3k.new_file() for _ in range(n)]
    for i, v in enumerate(views):
        v.buffer.title = f"t{i}"
        u3k._update_tab(v)
    pump(lambda: False, timeout=0.05)
    return views


def _centre(r: wx.Rect) -> wx.Point:
    return wx.Point(r.x + r.width // 2, r.y + r.height // 2)


def _tab_centre(bar: TabBar, index: int) -> wx.Point:
    r = bar.tab_rect(index)
    assert r is not None, f"tab {index} not visible"
    return wx.Point(
        r.x + bar.FromDIP(14), r.y + r.height // 2
    )  # on the title, not the close button


def _mouse(win: wx.Window, kind: int, pt: wx.Point, *, left: bool = False) -> None:
    evt = wx.MouseEvent(kind)
    evt.SetX(pt.x)
    evt.SetY(pt.y)
    evt.SetLeftDown(left)
    evt.SetEventObject(win)
    win.GetEventHandler().ProcessEvent(evt)


def _bar_point(bar: TabBar, nb: EditorTabs, pt: wx.Point) -> wx.Point:
    """A point of the editor area in ``bar``'s coordinates (a drag leaves the bar)."""
    return bar.ScreenToClient(nb.ClientToScreen(pt))


def _render(bar: TabBar) -> wx.Image:
    w, h = bar.GetClientSize()
    bmp = wx.Bitmap(w, h)
    dc = wx.MemoryDC(bmp)
    bar.draw(dc)
    dc.SelectObject(wx.NullBitmap)
    return bmp.ConvertToImage()


def _pixel(img: wx.Image, x: int, y: int) -> wx.Colour:
    return wx.Colour(img.GetRed(x, y), img.GetGreen(x, y), img.GetBlue(x, y))


def _rgb(c: wx.Colour) -> tuple[int, int, int]:
    return c.Red(), c.Green(), c.Blue()


# -- drawing / state ---------------------------------------------------------------------------
def test_bar_lists_titles_selection_and_markers(u3k) -> None:
    a, b, _c = _untitled(u3k, 3)
    nb = u3k.notebook
    assert isinstance(nb, EditorTabs)
    bar = nb.bar_of(a.page)
    assert bar is not None
    assert bar.list_entries() == [("t0", False), ("t1", False), ("t2", True)]
    b.AddText("x")
    assert pump(lambda: nb.GetPageText(1) == "t1" + DIRTY_MARK)
    b.buffer.deleted_on_disk = True
    u3k._update_tab(b)
    assert nb.GetPageText(1) == "t1" + DIRTY_MARK + " (deleted)"
    assert nb.GetPageToolTip(1) == "t1"  # untitled: the name (files: the full path)


def test_bar_draws_the_markdown_tab_look(u3k) -> None:
    """Selected tab = the editor's background with the accent line on top, the others the
    bar's colour; a line (the editor's top edge) runs under the other tabs only."""
    a, _b = _untitled(u3k, 2)
    nb = u3k.notebook
    theme = u3k.app.theme
    assert _rgb(nb.colours.active) == _rgb(colour(theme.color("background")))
    assert _rgb(nb.colours.fg) == _rgb(colour(theme.color("tab_inactive_foreground")))
    bar = nb.bar_of(a.page)
    img = _render(bar)
    h = bar.GetClientSize().height
    sel, other = bar.tab_rect(1), bar.tab_rect(0)
    assert sel is not None and other is not None
    assert _rgb(_pixel(img, sel.x + sel.width // 2, sel.y + 1)) == _rgb(nb.colours.accent)
    assert _rgb(_pixel(img, sel.x + 4, h - 3)) == _rgb(nb.colours.active)
    assert _rgb(_pixel(img, sel.x + 4, h - 1)) == _rgb(nb.colours.active)  # joined
    assert _rgb(_pixel(img, other.x + 4, h - 3)) == _rgb(nb.colours.bar)
    assert _rgb(_pixel(img, other.x + 4, h - 1)) == _rgb(nb.colours.line)


def test_theme_change_recolours_the_tabs(u3k, monkeypatch) -> None:
    _untitled(u3k, 1)
    nb = u3k.notebook
    theme = u3k.app.theme
    changed = dataclasses.replace(theme, ui={**theme.ui, "background": "#102030"})
    monkeypatch.setattr(u3k.app, "theme", changed)
    u3k.apply_chrome_theme()
    assert _rgb(nb.colours.active) == (0x10, 0x20, 0x30)


# -- mouse ------------------------------------------------------------------------------------
def test_click_selects_and_reports_the_change(u3k) -> None:
    a, b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    bar = nb.bar_of(a.page)
    changes: list[Any] = []
    real = nb.on_page_changed
    nb.on_page_changed = lambda: (changes.append(nb.GetCurrentPage()), real and real())
    pt = _tab_centre(bar, 0)
    _mouse(bar, wx.wxEVT_LEFT_DOWN, pt, left=True)
    _mouse(bar, wx.wxEVT_LEFT_UP, pt)
    assert u3k.active_view() is a
    assert changes == [a.page]
    assert c.page.IsShown() is False and a.page.IsShown()
    bar.press(_tab_centre(bar, 1))
    bar.release(_tab_centre(bar, 1))
    assert u3k.active_view() is b


def test_close_button_and_middle_click_close_tabs(u3k, answers) -> None:
    a, b, c = _untitled(u3k, 3)
    bar = u3k.notebook.bar_of(a.page)
    r = bar.tab_rect(2)
    close = _centre(bar.close_rect(r))
    bar.press(close)
    bar.release(close)
    assert pump(lambda: c not in u3k.views())
    _mouse(bar, wx.wxEVT_MIDDLE_UP, _tab_centre(bar, 0))
    assert pump(lambda: u3k.views() == [b])
    # a close press released elsewhere closes nothing
    r = bar.tab_rect(0)
    bar.press(_centre(bar.close_rect(r)))
    bar.release(wx.Point(r.x + 2, r.y + 2))
    pump(lambda: False, timeout=0.1)
    assert u3k.views() == [b]


def test_close_button_asks_about_unsaved_changes(u3k, answers) -> None:
    (a,) = _untitled(u3k, 1)
    a.AddText("x")
    bar = u3k.notebook.bar_of(a.page)
    answers.save = "cancel"
    close = _centre(bar.close_rect(bar.tab_rect(0)))
    bar.press(close)
    bar.release(close)
    assert pump(lambda: answers.kinds() == ["save"])
    assert u3k.views() == [a]


def test_right_click_opens_the_tab_menu_for_the_clicked_tab(u3k, monkeypatch) -> None:
    a, _b, _c = _untitled(u3k, 3)
    shown: list[int] = []
    monkeypatch.setattr(tab_ops, "show_tab_menu", lambda frame, idx: shown.append(idx))
    bar = u3k.notebook.bar_of(a.page)
    _mouse(bar, wx.wxEVT_RIGHT_UP, _tab_centre(bar, 1))
    assert shown == [1]
    assert u3k.notebook.GetSelection() == 2  # a right click doesn't select


def test_hover_shows_the_full_path_as_tooltip(u3k, tmp_path: Path) -> None:
    p = tmp_path / "x.txt"
    p.write_text("x\n")
    u3k.open_file(p)
    assert pump(lambda: u3k.find_view(normalize_path(p)) is not None)
    view = u3k.find_view(normalize_path(p))
    bar = u3k.notebook.bar_of(view.page)
    _mouse(bar, wx.wxEVT_MOTION, _tab_centre(bar, 0))
    assert bar.hover == 0
    assert bar.GetToolTipText() == str(normalize_path(p))
    _mouse(bar, wx.wxEVT_LEAVE_WINDOW, wx.Point(0, 0))
    assert bar.hover == -1


def test_drag_reorders_within_the_bar(u3k) -> None:
    a, b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    bar = nb.bar_of(a.page)
    last = bar.tab_rect(2)
    assert last is not None
    target = wx.Point(last.x + last.width - 3, last.y + 5)
    _mouse(bar, wx.wxEVT_LEFT_DOWN, _tab_centre(bar, 0), left=True)
    _mouse(bar, wx.wxEVT_MOTION, target, left=True)
    assert bar.dragging and bar.drop_index == 3
    assert nb.drop is not None and nb.drop.kind == "bar"
    _mouse(bar, wx.wxEVT_LEFT_UP, target)
    assert not bar.HasCapture()
    assert u3k.views() == [b, c, a]
    assert u3k.active_view() is a  # the dragged tab is the current one
    assert bar.drop_index is None


def test_drag_to_an_edge_splits_and_between_groups_moves(u3k) -> None:
    a, b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    bar = nb.bar_of(a.page)
    area = nb._groups[nb.group_of(a.page)].page_rect
    edge = _bar_point(bar, nb, wx.Point(area.x + area.width - 8, area.y + area.height // 2))
    bar.press(_tab_centre(bar, 0))
    bar.move(edge)
    assert nb.drop is not None and (nb.drop.kind, nb.drop.side) == ("split", "right")
    bar.release(edge)
    assert nb.group_count() == 2
    assert nb.groups() == [[b.page, c.page], [a.page]]
    assert u3k.active_view() is a
    # b: from the left bar onto the right group's bar (after a)
    left, right = nb.bar_of(b.page), nb.bar_of(a.page)
    assert left is not right
    ra = right.tab_rect(0)
    onto = _bar_point(left, nb, right.GetPosition() + wx.Point(ra.x + ra.width - 2, ra.y + 4))
    left.press(_tab_centre(left, 0))
    left.move(onto)
    assert nb.drop is not None and nb.drop.kind == "bar" and nb.drop.index == 1
    left.release(onto)
    assert nb.groups() == [[c.page], [a.page, b.page]]
    # the last tab of a group dragged into the middle of the other group: the group goes
    other = nb._groups[nb.group_of(a.page)].page_rect
    middle = _bar_point(left, nb, _centre(other))
    left.press(_tab_centre(left, 0))
    left.move(middle)
    assert nb.drop is not None and nb.drop.area
    left.release(middle)
    assert nb.group_count() == 1
    assert nb.groups() == [[a.page, b.page, c.page]]
    pump(lambda: False, timeout=0.05)  # the emptied bar is destroyed after the event


def test_a_lone_tab_cant_split_its_own_group(u3k) -> None:
    (a,) = _untitled(u3k, 1)
    nb = u3k.notebook
    bar = nb.bar_of(a.page)
    area = nb._groups[nb.group_of(a.page)].page_rect
    edge = _bar_point(bar, nb, wx.Point(area.x + area.width - 8, area.y + area.height // 2))
    bar.press(_tab_centre(bar, 0))
    bar.move(edge)
    assert nb.drop is None
    bar.release(edge)
    assert nb.group_count() == 1


# -- splits -----------------------------------------------------------------------------------
def test_split_commands_move_to_the_neighbouring_group(u3k) -> None:
    a, b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    assert u3k.run_command("view.split_right")  # c → new right group
    assert nb.groups() == [[a.page, b.page], [c.page]]
    u3k.focus_view(b)
    assert u3k.run_command("view.split_right")  # into the existing right group
    assert nb.groups() == [[a.page], [c.page, b.page]]
    assert u3k.active_view() is b
    assert u3k.run_command("view.split_down")  # b → a new group below the right one
    assert nb.groups() == [[a.page], [c.page], [b.page]]
    rects = {p: nb._groups[nb.group_of(p)].page_rect for p in (a.page, b.page, c.page)}
    assert rects[c.page].x == rects[b.page].x and rects[c.page].y < rects[b.page].y
    assert rects[a.page].x < rects[c.page].x
    assert u3k.run_command("view.unsplit_all")
    assert nb.groups() == [[a.page, c.page, b.page]]
    assert u3k.active_view() is b


def test_focus_group_moves_between_groups(u3k) -> None:
    a, b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    assert not nb.focus_group("next")  # one group
    assert u3k.run_command("view.split_right")  # [a, b] | [c]
    u3k.focus_view(b)
    assert u3k.run_command("view.split_right")  # [a] | [c, b]
    assert u3k.run_command("view.split_down")  # [a] | [c] over [b]
    assert nb.groups() == [[a.page], [c.page], [b.page]]
    assert u3k.active_view() is b
    assert u3k.run_command("view.focus_group", {"direction": "top"})
    assert u3k.active_view() is c
    assert u3k.run_command("view.focus_group", {"direction": "left"})
    assert u3k.active_view() is a
    assert not nb.focus_group("left")  # the edge of the editor area
    assert u3k.run_command("view.focus_group", {"direction": "right"})
    assert u3k.active_view() is c
    assert u3k.run_command("view.focus_group", {"direction": "last"})
    assert u3k.active_view() is a
    assert u3k.run_command("view.focus_group", {"direction": "previous"})  # wraps
    assert u3k.active_view() is b
    assert u3k.run_command("view.focus_group")  # next, wraps
    assert u3k.active_view() is a
    assert nb.is_active_group(nb.group_of(a.page))
    with pytest.raises(ValueError):
        nb.focus_group("up")


def test_focus_in_another_group_makes_its_tab_current(u3k) -> None:
    a, _b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    assert u3k.run_command("view.split_right")
    u3k.focus_view(a)
    assert u3k.active_view() is a
    evt = wx.ChildFocusEvent(c)
    evt.SetEventObject(c)
    nb.GetEventHandler().ProcessEvent(evt)  # e.g. a click into the right editor
    assert u3k.active_view() is c
    assert nb.is_active_group(nb.group_of(c.page))


def test_sash_drag_resizes_the_groups(u3k) -> None:
    _a, _b, c = _untitled(u3k, 3)
    nb = u3k.notebook
    assert u3k.run_command("view.split_right")
    (sash,) = nb.sashes()
    right = nb._groups[nb.group_of(c.page)]
    before = right.page_rect.width
    nb.drag_sash(sash, 60)
    assert right.page_rect.width == before - 60
    assert c.page.GetSize().width == before - 60
    # with the mouse on the sash itself
    (sash,) = nb.sashes()
    x, y, w, h = sash.rect
    start = wx.Point(x + w // 2, y + h // 2)
    _mouse(nb, wx.wxEVT_LEFT_DOWN, start, left=True)
    moved = wx.Point(start.x + 30, start.y)
    _mouse(nb, wx.wxEVT_MOTION, moved, left=True)
    _mouse(nb, wx.wxEVT_LEFT_UP, moved)
    assert right.page_rect.width == before - 90


def _project(tmp_path: Path, n: int) -> tuple[Path, list[Path]]:
    root = normalize_path(tmp_path / "groups")
    root.mkdir()
    files = []
    for i in range(n):
        f = root / f"f{i}.txt"
        f.write_text(f"file {i}\n")
        files.append(f)
    return root, files


def _state(p: Path) -> ViewState:
    return ViewState(path=p, display_name=p.name, syntax="plain")


def test_split_layout_is_saved_and_restored(u3k, tmp_path: Path) -> None:
    root, files = _project(tmp_path, 4)
    u3k.workspace.load(root)
    wait_project(u3k)
    for f in files:
        u3k.open_file(f)
        assert pump(lambda f=f: u3k.find_view(f) is not None)
    nb = u3k.notebook
    views = [u3k.find_view(f) for f in files]
    u3k.focus_view(views[2])
    assert u3k.run_command("view.split_right")  # f2 right
    u3k.focus_view(views[3])
    assert u3k.run_command("view.split_right")  # f3 into the right group
    assert u3k.run_command("view.split_down")  # f3 below f2
    (outer, _inner) = sorted(nb.sashes(), key=lambda s: s.rect[3], reverse=True)
    nb.drag_sash(outer, -80)
    u3k.focus_view(views[0])
    session, _buffers, _hist = capture(u3k)
    assert [[t.path for t in g.tabs] for g in session.groups] == [
        [files[0], files[1]],
        [files[2]],
        [files[3]],
    ]
    assert session.active_group == 0 and session.groups[0].active == 0
    assert session.layout.orientation == "horizontal"
    ratios = list(session.layout.ratios)
    assert ratios[0] < 0.5
    assert session.misc["tab_layout"]["children"][1]["orientation"] == "vertical"
    # leave (the session is saved), drop the warm workspace, come back: restored from disk
    other = normalize_path(tmp_path / "other")
    other.mkdir()
    u3k.workspace.switch(other)
    wait_project(u3k)
    assert pump(lambda: not u3k.workspace._saving)
    u3k.workspace._evict(0)
    u3k.workspace.switch(root)
    wait_project(u3k)
    wait_tabs(u3k)
    nb = u3k.notebook
    assert nb.group_count() == 3
    groups = [[getattr(p, "path", None) or p.view.buffer.path for p in g] for g in nb.groups()]
    assert groups == [[files[0], files[1]], [files[2]], [files[3]]]
    assert u3k.active_view() is not None and u3k.active_view().buffer.path == files[0]
    # every group shows its tab: the shown placeholders of the other groups are built too
    assert pump(lambda: not any(isinstance(p, TabPlaceholder) for p in nb.visible_pages()))
    assert isinstance(nb.GetPage(1), TabPlaceholder)  # f1: not shown, still a placeholder
    snap = capture(u3k)[0]
    assert snap.layout.ratios == pytest.approx(ratios, abs=0.02)


def test_restore_of_an_old_single_group_session(u3k, tmp_path: Path) -> None:
    root, files = _project(tmp_path, 2)
    session = Session(
        project_root=root,
        groups=[GroupState([_state(f) for f in files], 1)],
        sidebar=SidebarState(),
    )
    u3k.app.sessions.save(session, {}, {})
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    assert u3k.notebook.group_count() == 1
    assert u3k.active_view().buffer.path == files[1]


def test_restore_with_a_damaged_layout_falls_back_to_a_row(u3k, tmp_path: Path) -> None:
    root, files = _project(tmp_path, 3)
    session = Session(
        project_root=root,
        groups=[GroupState([_state(f)]) for f in files],
        active_group=2,
        layout=LayoutState("vertical", [1, 1, 2]),
        sidebar=SidebarState(),
        misc={"tab_layout": {"orientation": "sideways"}},
    )
    u3k.app.sessions.save(session, {}, {})
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    nb = u3k.notebook
    assert nb.group_count() == 3
    assert u3k.active_view().buffer.path == files[2]
    tops = [nb._groups[gid].page_rect.y for gid in nb.group_ids()]
    assert tops[0] < tops[1] < tops[2]  # stacked (vertical)


def test_park_and_resume_keep_the_groups(u3k, tmp_path: Path) -> None:
    root, _files = _project(tmp_path, 0)
    other = normalize_path(tmp_path / "other")
    other.mkdir()
    u3k.workspace.load(root)
    wait_project(u3k)
    a, b, c = _untitled(u3k, 3)
    assert u3k.run_command("view.split_right")
    nb = u3k.notebook
    u3k.workspace.switch(other)
    wait_project(u3k)
    assert u3k.notebook is not nb and u3k.notebook.GetPageCount() == 0
    assert u3k.notebook.group_count() == 1
    u3k.workspace.switch(root)
    assert u3k.notebook is nb
    assert nb.groups() == [[a.page, b.page], [c.page]]
    assert nb.IsShown() and a.page.IsShown() is False and c.page.IsShown()


# -- overflow ---------------------------------------------------------------------------------
def test_overflow_scrolls_and_lists_the_tabs(u3k) -> None:
    views = _untitled(u3k, 24)
    for i, v in enumerate(views):
        v.buffer.title = f"a_long_file_name_number_{i:02d}.py"
        u3k._update_tab(v)
    nb = u3k.notebook
    bar = nb.bar_of(views[0].page)
    pump(lambda: False, timeout=0.05)
    geo = bar.geometry()
    assert geo.overflow and {"left", "right", "list"} <= set(geo.buttons)
    assert bar.tab_rect(23) is not None  # the selected (last) tab is visible
    assert bar.tab_rect(0) is None
    first = bar.first
    bar.press(_centre(geo.buttons["left"]))
    bar.release(_centre(geo.buttons["left"]))
    assert bar.first == first - 1
    _mouse(bar, wx.wxEVT_MOUSEWHEEL, wx.Point(5, 5))  # rotation 0: nothing
    assert len(bar.list_entries()) == 24
    bar.choose(0)  # from the tab list
    assert u3k.active_view() is views[0]
    assert bar.tab_rect(0) is not None


# -- no repaint storms ------------------------------------------------------------------------
def test_typing_does_not_repaint_the_tab_bar(u3k, monkeypatch) -> None:
    (a,) = _untitled(u3k, 1)
    a.AddText("x")  # dirty once: one title change
    pump(lambda: False, timeout=0.05)
    bar = u3k.notebook.bar_of(a.page)
    calls: list[int] = []
    real = bar.invalidate
    monkeypatch.setattr(bar, "invalidate", lambda **kw: (calls.append(1), real(**kw)))
    for _ in range(30):
        a.AddText("y")
    pump(lambda: False, timeout=0.1)
    assert calls == []


# -- other pages ------------------------------------------------------------------------------
def test_non_editor_tab_in_a_group(u3k) -> None:
    a, _b = _untitled(u3k, 2)
    nb = u3k.notebook
    panel = wx.Panel(nb)  # stands in for the documentation tab
    nb.AddPage(panel, "Documentation", select=True)
    assert u3k.active_view() is None
    assert nb.split_page(panel, "right")
    assert nb.GetCurrentPage() is panel and nb.group_count() == 2
    bar = nb.bar_of(panel)
    _mouse(bar, wx.wxEVT_MIDDLE_UP, _tab_centre(bar, 0))
    assert pump(lambda: nb.GetPageIndex(panel) < 0)
    assert nb.group_count() == 1
    assert u3k.active_view() is not None and a in u3k.views()
