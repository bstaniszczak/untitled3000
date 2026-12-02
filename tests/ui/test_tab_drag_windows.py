"""Dragging tabs between windows (ui/tab_drag.py, F4): onto another window's tab bar, to an
edge of another window's group (a new group there), out of every window (a new floating
window), the only tab of a floating window (the window moves); a drag inside one window
works as before. GUI tests (CI); the windows are placed side by side off-screen."""

from __future__ import annotations

from typing import Any

import pytest
import wx

from tests.ui.conftest import pump
from tests.ui.test_floating_window import _floating
from tests.ui.test_tabs import _tab_centre
from untitled3000.ui.tab_drag import GRAB


def _beside(u3k: Any, win: Any) -> None:
    """The floating window right of the main window (both off-screen in quiet runs), the
    active area (new tabs open in it; see ``test_floating_window._floating``)."""
    r = u3k.GetScreenRect()
    win.SetSize(wx.Rect(r.x + r.width + 50, r.y, 700, 500))
    pump(lambda: False, timeout=0.05)
    u3k.focus_area(win.area)


def _screen(nb: Any, pt: wx.Point) -> wx.Point:
    return nb.ClientToScreen(pt)


def test_drag_a_tab_onto_another_windows_tab_bar(u3k: Any) -> None:
    a = u3k.new_file()
    b = u3k.new_file()
    win = _floating(u3k)
    _beside(u3k, win)
    u3k.focus_area(win.area)
    c = u3k.new_file()
    c.AddText("c")
    nb = win.notebook
    bar = u3k.notebook.bar_of(a.page)
    dest = nb.bar_of(c.page)
    r = dest.tab_rect(0)
    onto = bar.ScreenToClient(dest.ClientToScreen(wx.Point(r.x + 3, r.y + 4)))  # before c
    bar.press(_tab_centre(bar, 0))
    bar.move(onto)
    assert nb.drop is not None and nb.drop.kind == "bar" and nb.drop.index == 0
    assert u3k.notebook.drop is None  # the marker is in the other window only
    bar.release(onto)
    assert nb.drop is None
    assert [p.view.buffer.id for p in win.area.pages()] == [a.buffer.id, c.buffer.id]
    assert [p.view for p in u3k.areas.main.pages()] == [b]
    moved = win.area.pages()[0].view
    assert u3k.active_view() is moved and u3k.areas.active is win.area
    c.SetSavePoint()


def test_drag_a_tab_to_an_edge_of_another_window_splits_it(u3k: Any) -> None:
    a = u3k.new_file()
    u3k.new_file()
    win = _floating(u3k)
    _beside(u3k, win)
    u3k.new_file()
    nb = win.notebook
    page_rect = nb.group_rect(nb.group_ids()[0])
    x, y, w, h = page_rect
    edge = _screen(nb, wx.Point(x + w - 8, y + h // 2))
    bar = u3k.notebook.bar_of(a.page)
    bar.press(_tab_centre(bar, 0))
    bar.move(bar.ScreenToClient(edge))
    assert nb.drop is not None and (nb.drop.kind, nb.drop.side) == ("split", "right")
    bar.release(bar.ScreenToClient(edge))
    assert nb.group_count() == 2
    assert nb.groups()[1][0].view.buffer.id == a.buffer.id
    pump(lambda: False, timeout=0.05)


def test_drag_a_tab_out_of_every_window_opens_a_new_one(u3k: Any) -> None:
    a = u3k.new_file()
    a.AddText("kept")
    u3k.new_file()
    bar = u3k.notebook.bar_of(a.page)
    far = u3k.GetScreenRect().GetBottomRight() + wx.Point(3000, 3000)
    assert u3k.tab_drag.outside(far)
    bar.press(_tab_centre(bar, 0))
    bar.move(bar.ScreenToClient(far))
    assert u3k.notebook.drop is None
    bar.release(bar.ScreenToClient(far))
    assert pump(lambda: len(u3k.floating_windows()) == 1)
    win = u3k.floating_windows()[0]
    (page,) = win.area.pages()
    assert page.view.buffer.id == a.buffer.id and page.view.GetText() == "kept"
    assert u3k.areas.active is win.area and len(u3k.areas.main.pages()) == 1
    page.view.SetSavePoint()


def test_the_only_tab_of_a_floating_window_dragged_out_moves_the_window(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import floating_window

    monkeypatch.setattr(floating_window, "place", lambda rect: rect)  # stays off-screen
    win = _floating(u3k)
    _beside(u3k, win)
    view = u3k.new_file()
    far = win.GetScreenRect().GetBottomRight() + wx.Point(2000, 0)
    u3k.tab_drag.to_new_window(view.page, far)
    assert u3k.floating_windows() == [win] and win.area.holds(view.page)
    grab = win.FromDIP(wx.Size(*GRAB))
    assert win.GetPosition() == wx.Point(far.x - grab.width, far.y - grab.height)


def test_a_drag_inside_a_floating_window_reorders_its_tabs(u3k: Any) -> None:
    win = _floating(u3k)
    _beside(u3k, win)
    a = u3k.new_file()
    b = u3k.new_file()
    nb = win.notebook
    bar = nb.bar_of(a.page)
    last = bar.tab_rect(1)
    assert last is not None
    target = wx.Point(last.x + last.width - 3, last.y + 5)
    bar.press(_tab_centre(bar, 0))
    bar.move(target)
    assert nb.drop is not None and nb.drop.index == 2
    bar.release(target)
    assert [p.view for p in win.area.pages()] == [b, a]  # the same pages: nothing re-created


def test_a_drag_cancelled_clears_the_marker_of_the_other_window(u3k: Any) -> None:
    a = u3k.new_file()
    win = _floating(u3k)
    _beside(u3k, win)
    c = u3k.new_file()
    nb = win.notebook
    dest = nb.bar_of(c.page)
    bar = u3k.notebook.bar_of(a.page)
    onto = bar.ScreenToClient(dest.ClientToScreen(wx.Point(4, 4)))
    bar.press(_tab_centre(bar, 0))
    bar.move(onto)
    assert nb.drop is not None
    bar.ReleaseMouse()  # e.g. Alt+Tab during the drag
    bar.ProcessEvent(wx.MouseCaptureLostEvent())
    assert nb.drop is None and u3k.notebook.drop is None
    assert u3k.areas.main.holds(a.page)
