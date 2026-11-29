"""wx key events → normalised key strings (ui/keys.py)."""

from __future__ import annotations

import pytest
import wx

from untitled3000.ui.keys import key_from_event


def _event(code: int, **mods: bool) -> wx.KeyEvent:
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(code)
    evt.SetControlDown(mods.get("ctrl", False))
    evt.SetRawControlDown(mods.get("raw_ctrl", mods.get("ctrl", False)))
    evt.SetAltDown(mods.get("alt", False))
    evt.SetShiftDown(mods.get("shift", False))
    evt.SetMetaDown(mods.get("meta", False))
    return evt


def test_plain_and_shifted_keys(wx_app: wx.App) -> None:
    assert key_from_event(_event(ord("R"))) == "r"
    assert key_from_event(_event(ord("4"), shift=True)) == "shift+4"
    assert key_from_event(_event(wx.WXK_ESCAPE)) == "escape"


@pytest.mark.skipif(wx.Platform != "__WXMAC__", reason="macOS modifiers")
def test_macos_command_is_ctrl_and_control_is_super(wx_app: wx.App) -> None:
    # Command+R: wx reports Command as ControlDown, RawControlDown stays False
    assert key_from_event(_event(ord("R"), ctrl=True, raw_ctrl=False)) == "ctrl+r"
    # the physical Control key: RawControlDown only (MetaDown is False in wxPython 4.3)
    assert key_from_event(_event(ord("R"), raw_ctrl=True)) == "super+r"
    assert key_from_event(_event(ord("R"), ctrl=True, raw_ctrl=True)) == "ctrl+super+r"


@pytest.mark.skipif(wx.Platform == "__WXMAC__", reason="Windows / Linux modifiers")
def test_ctrl_is_ctrl_elsewhere(wx_app: wx.App) -> None:
    assert key_from_event(_event(ord("R"), ctrl=True)) == "ctrl+r"
