"""Floating editor windows in the session and with the project (F5 of the floating windows):
capture into ``misc["windows"]``, restore with lazy placeholders on the displays connected
now, park / resume / discard with the project, hot exit, and the window-wide operations
(save all, close all, file renames, theme) over every area.

The floating window frame itself is F4 (``MainFrame.create_floating_window`` /
``close_floating_window``); here a stand-in with the same two entry points builds a bare
child frame with its own tabs, like tests/ui/test_editor_areas.py. GUI tests (they run on CI).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, show, wait_project, wait_tabs
from untitled3000.core import tab_layout
from untitled3000.core.events import BufferClosed
from untitled3000.core.session import GroupState, Session, SessionStore, ViewState, WindowGeometry
from untitled3000.core.settings import parse_settings_object
from untitled3000.core.textfile import TextFormat
from untitled3000.core.window_session import (
    FloatingWindowState,
    floating_windows,
    parse_active_window,
    set_windows,
)
from untitled3000.ui.editor.page import EditorPage
from untitled3000.ui.editor_area import EditorArea, area_of
from untitled3000.ui.lazy_tabs import TabPlaceholder
from untitled3000.ui.status_bar import StatusBarController
from untitled3000.ui.tabs import EditorTabs
from untitled3000.ui.workspace import capture

FMT = TextFormat()


class _Host(wx.Frame):
    """A floating window stand-in; never really maximised (a quiet test window must not
    grow over the screen)."""

    maximized = False

    def Maximize(self, maximize: bool = True) -> None:
        self.maximized = maximize

    def IsMaximized(self) -> bool:
        return self.maximized


class Floating:
    """``create_floating_window`` / ``close_floating_window`` of the window under test."""

    def __init__(self, frame: Any) -> None:
        self.frame = frame
        self.rects: list[wx.Rect | None] = []
        self.activate: list[bool] = []
        self.closed: list[tuple[wx.Frame, bool]] = []
        self.fail: Exception | None = None  # raised by the next create

    def create(
        self, *, rect: wx.Rect | None = None, window_id: int | None = None, activate: bool = True
    ) -> _Host:
        if self.fail is not None:
            error, self.fail = self.fail, None
            raise error
        self.activate.append(activate)
        frame = self.frame
        host = _Host(frame, title="floating", size=(600, 400))
        nb = EditorTabs(host, frame.app.dispatcher)
        area = EditorArea(frame, host, nb, window_id=window_id or len(frame.areas.all()))
        area.status = StatusBarController(frame, area)
        frame.add_area(area)
        self.rects.append(rect)
        show(host)  # off-screen: the rectangle asked for is only recorded
        return host

    def close(self, win: wx.Frame, *, move_tabs_to_main: bool = True) -> None:
        self.closed.append((win, move_tabs_to_main))
        area = area_of(win)
        assert area is not None
        assert move_tabs_to_main or area.notebook.GetPageCount() == 0
        self.frame.remove_area(area)
        win.Destroy()

    def area(self) -> EditorArea:
        """A new floating window's area; the activations that showing windows causes
        arrive now, not in the middle of a test (see test_editor_areas.floating)."""
        area = area_of(self.create()) or pytest.fail("no area")
        pump(lambda: False, timeout=0.2)
        return area


@pytest.fixture
def floating(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> Floating:
    stand_in = Floating(u3k)
    monkeypatch.setattr(u3k, "create_floating_window", stand_in.create, raising=False)
    monkeypatch.setattr(u3k, "close_floating_window", stand_in.close, raising=False)
    pump(lambda: False, timeout=0.1)
    return stand_in


def _project(tmp_path: Path, name: str = "proj", files: tuple[str, ...] = ("a", "b", "c")) -> Path:
    root = tmp_path / name
    root.mkdir()
    for f in files:
        (root / f"{f}.txt").write_bytes(f"{f} text\n".encode())
    return root.resolve()


def _state(path: Path, **kw: Any) -> ViewState:
    return ViewState(path=path, display_name=path.name, **kw)


def _open_in(frame: Any, area: EditorArea, path: Path) -> Any:
    frame.focus_area(area)
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    view = frame.find_view(path)
    assert area.holds(view.page)
    return view


def _on_primary() -> tuple[int, int]:
    a = wx.Display(max(0, wx.Display.GetFromPoint(wx.Point(0, 0)))).GetClientArea()
    for i in range(wx.Display.GetCount()):
        if wx.Display(i).IsPrimary():
            a = wx.Display(i).GetClientArea()
    return a.x, a.y


# -- capture ------------------------------------------------------------------------------------
def test_capture_saves_floating_windows_their_groups_and_unsaved_text(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    u3k.workspace.load(root)
    wait_project(u3k)
    _open_in(u3k, u3k.areas.main, root / "a.txt")
    area = floating.area()
    _open_in(u3k, area, root / "b.txt")
    view_c = _open_in(u3k, area, root / "c.txt")
    assert u3k.run_command("view.split_right")  # c goes to a second group of the window
    untitled = u3k.new_file()
    untitled.AddText("floating draft")
    area.host.Maximize()

    session, buffers, _histories = capture(u3k)
    assert [v.path for v in session.views()] == [root / "a.txt"]  # the main window's
    [w] = floating_windows(session)
    assert [[v.display_name for v in g.tabs] for g in w.groups] == [
        ["b.txt"],
        ["c.txt", untitled.buffer.display_name],
    ]
    assert isinstance(w.layout, tab_layout.Split) and w.layout.children == [0, 1]
    assert w.active_group == 1 and w.groups[1].active == 1
    r = area.host.GetRect()
    assert (w.geometry.x, w.geometry.y, w.geometry.width, w.geometry.height) == (
        r.x,
        r.y,
        r.width,
        r.height,
    )
    assert w.geometry.maximized
    assert parse_active_window(session.misc) == 0  # the floating window was active
    draft = w.groups[1].tabs[1]
    assert draft.buffer_id is not None and buffers[draft.buffer_id][0] == "floating draft"
    u3k.focus_area(u3k.areas.main)
    session, _b, _h = capture(u3k)
    assert "active_window" not in session.misc
    untitled.SetSavePoint()
    view_c.SetSavePoint()


def test_a_session_without_floating_windows_has_no_windows_key(u3k: Any) -> None:
    u3k.new_file().AddText("x")
    session, _b, _h = capture(u3k)
    assert "windows" not in session.misc and "active_window" not in session.misc
    for v in u3k.views():
        v.SetSavePoint()


# -- restore ------------------------------------------------------------------------------------
def _save_floating(
    u3k: Any,
    root: Path,
    window: FloatingWindowState,
    *,
    main: list[ViewState] | None = None,
    buffers: dict[str, tuple[str, TextFormat]] | None = None,
    active: int | None = None,
) -> None:
    session = Session(project_root=root, groups=[GroupState(main or [])])
    set_windows(session, [window], active)
    u3k.app.sessions.save(session, buffers or {}, {})


def test_restore_reopens_a_floating_window_with_lazy_tabs(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    x, y = _on_primary()
    window = FloatingWindowState(
        WindowGeometry(x + 20, y + 30, 500, 400),
        [
            GroupState([_state(root / "b.txt"), _state(root / "c.txt")], 1),
            GroupState([ViewState(untitled_id="7", display_name="draft", buffer_id="d")]),
        ],
        tab_layout.Split("vertical", [0, 1], [0.4, 0.6]),
        0,
    )
    _save_floating(
        u3k, root, window, main=[_state(root / "a.txt")], buffers={"d": ("unsaved", FMT)}
    )
    u3k.workspace.load(root)
    wait_project(u3k)
    assert len(floating.rects) == 1
    rect = floating.rects[0]
    assert rect is not None  # on screen: kept as saved
    assert (rect.x, rect.y, rect.width, rect.height) == (x + 20, y + 30, 500, 400)
    [area] = u3k.areas.floating()
    nb = area.notebook
    assert nb.group_count() == 2
    assert [nb.GetPageText(nb.GetPageIndex(p)) for p in nb.groups()[0]] == ["b.txt", "c.txt"]
    assert pump(lambda: area.active_view() is not None)  # the shown tab of each group is built
    assert area.active_view().buffer.path == root / "c.txt"
    assert pump(lambda: not any(isinstance(p, TabPlaceholder) and p.dirty for p in _pages(area)))
    draft = next(v for v in u3k.views() if v.buffer.path is None)
    assert area.holds(draft.page) and draft.GetText() == "unsaved"
    assert isinstance(nb.groups()[0][0], TabPlaceholder)  # b: not shown, not built
    assert all(v.buffer.display_name != "recovered-d" for v in u3k.views())
    assert [v.buffer.path for v in [p.view for p in u3k.areas.main.pages()]] == [root / "a.txt"]
    draft.SetSavePoint()


def _pages(area: EditorArea) -> list[wx.Window]:
    nb = area.notebook
    return [nb.GetPage(i) for i in range(nb.GetPageCount())]


def test_restored_placeholder_of_a_floating_window_is_built_there(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400),
        [GroupState([_state(root / "b.txt"), _state(root / "c.txt")], 0)],
        0,
        0,
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")])
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    [area] = u3k.areas.floating()
    assert pump(lambda: area.active_view() is not None)
    ph = area.notebook.GetPage(1)
    assert isinstance(ph, TabPlaceholder)
    # opening its file (Goto Anything, the file tree) shows it in its own window
    u3k.open_file(root / "c.txt")
    assert pump(lambda: u3k.find_view(root / "c.txt") is not None)
    view = u3k.find_view(root / "c.txt")
    assert area.holds(view.page) and area.notebook.GetPageIndex(view.page) == 1
    assert u3k.areas.active is area
    assert u3k.areas.main.notebook.GetPageCount() == 1


def test_restore_makes_the_saved_active_window_active(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400), [GroupState([_state(root / "b.txt")])], 0, 0
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")], active=0)
    u3k.workspace.load(root)
    wait_project(u3k)
    [area] = u3k.areas.floating()
    assert u3k.areas.active is area
    assert pump(lambda: u3k.active_view() is not None)
    assert u3k.active_view().buffer.path == root / "b.txt"


def test_restore_moves_a_window_of_a_missing_monitor_onto_the_primary_one(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(-90000, -90000, 500, 400, True), [GroupState([_state(root / "b.txt")])]
    )
    _save_floating(u3k, root, window)
    u3k.workspace.load(root)
    wait_project(u3k)
    [rect] = floating.rects
    assert rect is not None
    on_screen = any(
        wx.Display(i).GetClientArea().Contains(rect.GetTopLeft())
        for i in range(wx.Display.GetCount())
    )
    assert on_screen and (rect.width, rect.height) == (500, 400)
    [area] = u3k.areas.floating()
    assert area.host.IsMaximized()  # kept


def test_a_file_in_both_windows_opens_once_in_the_floating_one(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400), [GroupState([_state(root / "a.txt")])]
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt"), _state(root / "b.txt")])
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    [area] = u3k.areas.floating()
    assert pump(lambda: area.active_view() is not None)
    assert area.active_view().buffer.path == root / "a.txt"
    nb = u3k.notebook
    assert [nb.GetPageText(i) for i in range(nb.GetPageCount())] == ["b.txt"]


def test_a_window_with_nothing_to_restore_is_not_opened(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    empty_untitled = ViewState(untitled_id="5", display_name="untitled-5")  # no text saved
    window = FloatingWindowState(WindowGeometry(0, 0, 500, 400), [GroupState([empty_untitled])])
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")])
    u3k.workspace.load(root)
    wait_project(u3k)
    assert floating.rects == [] and u3k.areas.floating() == []


def test_a_window_that_cannot_be_opened_sends_its_tabs_to_the_main_window(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    """F4 refuses a window beyond MAX_WINDOWS (RuntimeError): the restore goes on, the
    window's tabs (and their unsaved text) open in the main window."""
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400),
        [GroupState([_state(root / "b.txt"), ViewState(untitled_id="3", buffer_id="d")])],
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")], buffers={"d": ("t", FMT)})
    floating.fail = RuntimeError("too many floating windows")
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    assert u3k.areas.floating() == []
    nb = u3k.notebook
    assert nb.GetPageCount() == 3
    draft = next(v for v in u3k.views() if v.buffer.path is None)
    assert draft.GetText() == "t"
    assert u3k.active_view() is not None  # after_restore ran
    for v in u3k.views():
        v.SetSavePoint()


def test_restored_windows_are_opened_without_activation(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400), [GroupState([_state(root / "b.txt")])]
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")])
    u3k.workspace.load(root)
    wait_project(u3k)
    assert floating.activate == [False]
    assert u3k.areas.active is u3k.areas.main  # the saved active window: the main one
    assert pump(lambda: u3k.active_view() is not None)
    assert u3k.active_view().buffer.path == root / "a.txt"


def test_geometry_of_a_window_minimised_before_any_capture(
    u3k: Any, floating: Floating, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from untitled3000.ui.workspace import window_geometry

    root = _project(tmp_path)
    x, y = _on_primary()
    window = FloatingWindowState(
        WindowGeometry(x + 10, y + 10, 500, 400), [GroupState([_state(root / "b.txt")])]
    )
    _save_floating(u3k, root, window)
    u3k.workspace.load(root)
    wait_project(u3k)
    [area] = u3k.areas.floating()
    monkeypatch.setattr(area.host, "IsIconized", lambda: True)
    assert window_geometry(area) == WindowGeometry(x + 10, y + 10, 500, 400)  # as restored
    fresh = floating.area()  # never captured nor restored: next to the main window
    monkeypatch.setattr(fresh.host, "IsIconized", lambda: True)
    g = window_geometry(fresh)
    main = u3k.GetRect()
    assert (g.x, g.y, g.width, g.height) == (main.x + 40, main.y + 40, 800, 600)


def test_without_floating_windows_their_tabs_open_in_the_main_window(
    u3k: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Before the floating window frame exists (or when none can be created): nothing is
    lost, the tabs join the main window."""
    monkeypatch.setattr(u3k, "create_floating_window", None, raising=False)
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400),
        [GroupState([_state(root / "b.txt"), ViewState(untitled_id="3", buffer_id="d")])],
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")], buffers={"d": ("t", FMT)})
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    nb = u3k.notebook
    assert nb.GetPageCount() == 3 and u3k.areas.floating() == []
    for v in u3k.views():
        v.SetSavePoint()


# -- hot exit -----------------------------------------------------------------------------------
def test_hot_exit_round_trip_keeps_floating_tabs_and_their_text(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    u3k.workspace.load(root)
    wait_project(u3k)
    area = floating.area()
    edited = _open_in(u3k, area, root / "b.txt")
    edited.AppendText("more\n")
    assert u3k.workspace.try_save_sync() is None
    session, buffers = SessionStore(u3k.app.paths.sessions_dir, local=u3k.app.local_state).load(
        root
    )
    [w] = floating_windows(session)
    [state] = w.views()
    assert state.path == root / "b.txt" and state.dirty
    assert state.buffer_id in buffers and buffers[state.buffer_id][0] == "b text\nmore\n"
    assert [v.display_name for v in session.views()] == []  # nothing recovered in main
    edited.SetSavePoint()


# -- projects -----------------------------------------------------------------------------------
def _projects(tmp_path: Path, *names: str) -> list[Path]:
    return [_project(tmp_path, n, (n,)) for n in names]


def test_floating_windows_follow_the_project(u3k: Any, floating: Floating, tmp_path: Path) -> None:
    a, b = _projects(tmp_path, "pa", "pb")
    u3k.workspace.load(a)
    wait_project(u3k)
    area = floating.area()
    view = _open_in(u3k, area, a / "pa.txt")
    view.AppendText("edit\n")
    u3k.workspace.switch(b)
    wait_project(u3k)
    assert u3k.areas.floating() == [] and not area.host.IsShown()
    assert view not in u3k.views() and view in u3k.all_views()  # parked, not gone
    assert u3k.areas.active is u3k.areas.main
    assert [ws_view for _ws, ws_view in u3k.workspace.unsaved_parked(all_dirty=True)] == [view]
    assert area.notebook in u3k.workspace_notebooks()
    u3k.workspace.switch(a)
    wait_project(u3k)
    assert u3k.areas.floating() == [area] and area.host.IsShown()
    assert u3k.find_view(a / "pa.txt") is view and area.holds(view.page)
    view.SetSavePoint()


def test_a_freed_project_closes_its_floating_windows(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    a, b, c = _projects(tmp_path, "fa", "fb", "fc")
    u3k.app.settings.set_layer("user", parse_settings_object({"projects": {"keep_warm": 1}}))
    closed: list[str] = []
    u3k.app.bus.on(BufferClosed, lambda e: closed.append(Path(e.path).name), owner="test")
    u3k.workspace.load(a)
    wait_project(u3k)
    area = floating.area()
    _open_in(u3k, area, a / "fa.txt")
    host = area.host
    u3k.workspace.switch(b)
    wait_project(u3k)
    u3k.workspace.switch(c)  # fa falls out of the warm set
    wait_project(u3k)
    assert pump(lambda: "fa.txt" in closed)
    assert pump(lambda: not host)
    assert floating.closed and floating.closed[0][1] is False


def test_switching_restores_the_floating_windows_of_a_cold_project(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    a, b = _projects(tmp_path, "ca", "cb")
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400), [GroupState([_state(b / "cb.txt")])]
    )
    _save_floating(u3k, b, window)
    u3k.workspace.load(a)
    wait_project(u3k)
    assert u3k.areas.floating() == []
    u3k.workspace.switch(b)
    wait_project(u3k)
    [area] = u3k.areas.floating()
    assert pump(lambda: area.active_view() is not None)
    assert area.active_view().buffer.path == b / "cb.txt"


def test_close_all_silently_closes_the_floating_windows(u3k: Any, floating: Floating) -> None:
    area = floating.area()
    u3k.focus_area(area)
    u3k.new_file().AddText("x")
    host = area.host
    u3k.close_all_silently()
    assert u3k.views() == [] and u3k.areas.floating() == []
    assert pump(lambda: not host)


# -- window-wide operations ---------------------------------------------------------------------
def test_close_all_and_save_all_reach_floating_placeholders(
    u3k: Any, floating: Floating, tmp_path: Path, answers: Any
) -> None:
    root = _project(tmp_path)
    window = FloatingWindowState(
        WindowGeometry(0, 0, 500, 400),
        [GroupState([_state(root / "b.txt"), _state(root / "c.txt")])],
    )
    _save_floating(u3k, root, window, main=[_state(root / "a.txt")])
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    [area] = u3k.areas.floating()
    assert pump(lambda: area.active_view() is not None)
    assert any(isinstance(p, TabPlaceholder) for p in _pages(area))
    assert root / "c.txt" in u3k.lazy.paths()
    assert u3k.close_all()
    assert area.notebook.GetPageCount() == 0 and u3k.notebook.GetPageCount() == 0


def test_realize_dirty_builds_hot_exit_tabs_of_floating_windows(
    u3k: Any, floating: Floating
) -> None:
    area = floating.area()
    state = ViewState(untitled_id="9", display_name="draft", buffer_id="z", dirty=True)
    ph = u3k.lazy.add(state, text=("pending", FMT), notebook=area.notebook)
    u3k.notebook.SetFocus()
    u3k.lazy.realize_dirty()
    assert not ph or area.notebook.GetPageIndex(ph) < 0
    [page] = _pages(area)
    assert isinstance(page, EditorPage) and page.view.GetText() == "pending"
    page.view.SetSavePoint()


def test_renaming_a_file_retitles_its_floating_placeholder(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    area = floating.area()
    ph = u3k.lazy.add(_state(root / "b.txt"), notebook=area.notebook)
    u3k.lazy.remap(root / "b.txt", root / "renamed.txt")
    assert ph.path == root / "renamed.txt"
    assert area.notebook.GetPageText(area.notebook.GetPageIndex(ph)) == "renamed.txt"
    u3k.lazy.drop_under(root / "renamed.txt")
    assert area.notebook.GetPageCount() == 0


def test_theme_changes_reach_floating_windows(u3k: Any, floating: Floating) -> None:
    area = floating.area()
    u3k.apply_chrome_theme()
    assert area.host.GetBackgroundColour() == u3k.GetBackgroundColour()
    assert area.notebook.colours == u3k.notebook.colours


def test_dont_save_drops_the_text_of_parked_floating_tabs(
    u3k: Any, floating: Floating, tmp_path: Path, answers: Any
) -> None:
    """Hot exit off, "Don't Save" on closing: the unsaved text of a parked project's floating
    tabs (a file and an untitled one) does not come back on the next start."""
    a, b = _projects(tmp_path, "na", "nb")
    u3k.app.settings.set_layer("user", parse_settings_object({"session": {"hot_exit": False}}))
    u3k.workspace.load(a)
    wait_project(u3k)
    area = floating.area()
    _open_in(u3k, area, a / "na.txt").AddText("EDIT ")
    u3k.focus_area(area)
    u3k.new_file().AddText("draft")
    u3k.workspace.switch(b)
    wait_project(u3k)
    sessions, local = u3k.app.sessions.sessions_dir, u3k.app.local_state
    answers.save = "discard"
    assert u3k.Close()
    pump(lambda: False, timeout=0.1)
    [names] = [names for kind, names in answers.calls if kind == "save"]
    assert "na.txt" in names and any(n.startswith("untitled") for n in names)
    assert (a / "na.txt").read_bytes() == b"na text\n"
    session, buffers = SessionStore(sessions, local=local).load(a)
    assert buffers == {}
    [w] = floating_windows(session)
    assert [(v.display_name, v.dirty) for v in w.views()] == [("na.txt", False)]


def test_resume_seeds_the_status_bars_of_floating_windows(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    from untitled3000.ui.status_bar import SB_LSP

    a, b = _projects(tmp_path, "sa", "sb")
    u3k.workspace.load(a)
    wait_project(u3k)
    area = floating.area()
    _open_in(u3k, area, a / "sa.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    u3k.set_lsp_status("pyright ready")  # while parked: the hidden bar misses it
    u3k.set_git_status("main")
    u3k.set_review_status("#12")
    assert area.status.bar.GetStatusText(SB_LSP) != "pyright ready"
    u3k._seed_status_bars([area])
    assert area.status.bar.GetStatusText(SB_LSP) == "pyright ready"
    assert (area.status.git_text, area.status.review_text) == ("main", "#12")


def test_check_missing_drops_a_floating_placeholder_of_a_deleted_file(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    area = floating.area()
    u3k.lazy.add(_state(root / "a.txt"), notebook=area.notebook)
    u3k.lazy.add(_state(root / "b.txt"), notebook=area.notebook)
    (root / "b.txt").unlink()
    u3k.lazy.check_missing()
    assert pump(lambda: area.notebook.GetPageCount() == 1)
    assert area.notebook.GetPageText(0) == "a.txt"  # (maybe built meanwhile: it was shown)


def test_resume_makes_the_floating_window_active_again(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    a, b = _projects(tmp_path, "ra", "rb")
    u3k.workspace.load(a)
    wait_project(u3k)
    area = floating.area()
    view = _open_in(u3k, area, a / "ra.txt")
    assert u3k.areas.active is area
    u3k.workspace.switch(b)
    wait_project(u3k)
    assert u3k.areas.active is u3k.areas.main
    u3k.workspace.switch(a)
    wait_project(u3k)
    assert u3k.areas.active is area and u3k.active_view() is view


def test_freeing_a_project_skips_a_floating_window_closed_meanwhile(
    u3k: Any, floating: Floating, tmp_path: Path
) -> None:
    a, b, c = _projects(tmp_path, "da", "db", "dc")
    u3k.app.settings.set_layer("user", parse_settings_object({"projects": {"keep_warm": 1}}))
    u3k.workspace.load(a)
    wait_project(u3k)
    gone = floating.area()
    _open_in(u3k, gone, a / "da.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    gone.host.Destroy()  # e.g. destroyed with its tabs while parked
    assert pump(lambda: not gone.host)
    u3k.workspace.switch(c)  # da is freed: no crash on the dead window's pages
    wait_project(u3k)
    assert all(ws.root != a for ws in u3k.workspace.warm.values())
    assert floating.closed == []  # nothing left to close
