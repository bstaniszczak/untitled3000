"""Window capture for the documentation screenshots (tools/gen_screenshots.py):
``platform.print_window`` draws a window into a bitmap even while it is covered; native
popup menus are found and closed from a timer while their modal loop runs."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
import wx

from tests.ui.conftest import pump, show
from untitled3000 import platform

pytestmark = pytest.mark.skipif(not platform.IS_WINDOWS, reason="PrintWindow / #32768 menus")

RED = wx.Colour(200, 30, 40)
GREEN = wx.Colour(20, 180, 60)


@pytest.fixture
def red_frame(wx_app: wx.App) -> Iterator[wx.Frame]:
    frame = wx.Frame(None, pos=(60, 60), size=(320, 220))
    panel = wx.Panel(frame)
    panel.SetBackgroundColour(RED)
    show(frame, keep_position=True)  # the menu test compares screen positions
    pump(lambda: False, timeout=0.2)
    yield frame
    frame.Destroy()
    pump(lambda: False, timeout=0.05)


def _grab(win: wx.Window) -> wx.Image:
    w, h = win.GetClientSize()
    bmp = wx.Bitmap(w, h, 32)
    dc = wx.MemoryDC(bmp)
    ok = platform.print_window(int(win.GetHandle()), int(dc.GetHandle()), client_only=True)
    dc.SelectObject(wx.NullBitmap)
    assert ok
    return bmp.ConvertToImage()


def test_print_window_draws_a_covered_window(red_frame: wx.Frame) -> None:
    cover = wx.Frame(None, pos=red_frame.GetPosition(), size=red_frame.GetSize())
    cover.SetBackgroundColour(GREEN)
    # created after red_frame, so above it in the z-order (Raise() would activate it)
    show(cover, keep_position=True)
    pump(lambda: False, timeout=0.2)
    try:
        img = _grab(red_frame)
        x, y = img.GetWidth() // 2, img.GetHeight() // 2
        assert (img.GetRed(x, y), img.GetGreen(x, y), img.GetBlue(x, y)) == (200, 30, 40)
    finally:
        cover.Destroy()


def test_print_window_without_a_window_or_dc_is_false() -> None:
    assert not platform.print_window(0, 0)


def test_popup_menu_is_found_and_closed_from_a_timer(red_frame: wx.Frame) -> None:
    assert platform.popup_menu_windows() == []
    menu = wx.Menu()
    menu.Append(wx.ID_ANY, "First item")
    menu.Append(wx.ID_ANY, "Second item")
    seen: list[list[tuple[int, platform.ScreenRect]]] = []

    def look() -> None:
        try:
            seen.append(platform.popup_menu_windows())
        finally:
            platform.close_popup_menu()  # ends the modal loop below

    wx.CallLater(300, look)
    red_frame.PopupMenu(menu, wx.Point(10, 10))  # returns once the menu is closed
    menu.Destroy()
    assert seen and len(seen[0]) == 1
    hwnd, (left, top, right, bottom) = seen[0][0]
    assert hwnd and right - left > 0 and bottom - top > 0
    origin = red_frame.ClientToScreen(wx.Point(10, 10))
    assert abs(left - origin.x) < 40 and abs(top - origin.y) < 40
    assert platform.popup_menu_windows() == []
