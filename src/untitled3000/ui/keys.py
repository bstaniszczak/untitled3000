"""wx key events → normalised key strings (see core.keymap)."""

from __future__ import annotations

import wx

from untitled3000 import platform

_MODIFIER_CODES = {
    wx.WXK_CONTROL,
    wx.WXK_SHIFT,
    wx.WXK_ALT,
    wx.WXK_WINDOWS_LEFT,
    wx.WXK_WINDOWS_RIGHT,
    wx.WXK_WINDOWS_MENU,
    wx.WXK_RAW_CONTROL,
    wx.WXK_CAPITAL,
    wx.WXK_NUMLOCK,
    wx.WXK_SCROLL,
}

_NAMED: dict[int, str] = {
    wx.WXK_ESCAPE: "escape",
    wx.WXK_RETURN: "enter",
    wx.WXK_NUMPAD_ENTER: "enter",
    wx.WXK_TAB: "tab",
    wx.WXK_SPACE: "space",
    wx.WXK_BACK: "backspace",
    wx.WXK_DELETE: "delete",
    wx.WXK_NUMPAD_DELETE: "delete",
    wx.WXK_INSERT: "insert",
    wx.WXK_NUMPAD_INSERT: "insert",
    wx.WXK_HOME: "home",
    wx.WXK_NUMPAD_HOME: "home",
    wx.WXK_END: "end",
    wx.WXK_NUMPAD_END: "end",
    wx.WXK_PAGEUP: "pageup",
    wx.WXK_NUMPAD_PAGEUP: "pageup",
    wx.WXK_PAGEDOWN: "pagedown",
    wx.WXK_NUMPAD_PAGEDOWN: "pagedown",
    wx.WXK_UP: "up",
    wx.WXK_NUMPAD_UP: "up",
    wx.WXK_DOWN: "down",
    wx.WXK_NUMPAD_DOWN: "down",
    wx.WXK_LEFT: "left",
    wx.WXK_NUMPAD_LEFT: "left",
    wx.WXK_RIGHT: "right",
    wx.WXK_NUMPAD_RIGHT: "right",
    wx.WXK_ADD: "+",
    wx.WXK_NUMPAD_ADD: "+",
    wx.WXK_SUBTRACT: "-",
    wx.WXK_NUMPAD_SUBTRACT: "-",
    wx.WXK_MULTIPLY: "*",
    wx.WXK_NUMPAD_MULTIPLY: "*",
    wx.WXK_DIVIDE: "/",
    wx.WXK_NUMPAD_DIVIDE: "/",
    wx.WXK_PAUSE: "pause",
    wx.WXK_PRINT: "printscreen",
    wx.WXK_MENU: "contextmenu",
}
_NAMED.update({getattr(wx, f"WXK_F{i}"): f"f{i}" for i in range(1, 25)})
_NAMED.update({getattr(wx, f"WXK_NUMPAD{i}"): str(i) for i in range(10)})


def _super_down(evt: wx.KeyboardState) -> bool:
    """The ``super`` modifier: the Windows / Meta key on Linux, the physical Control key on
    macOS. wx on macOS reports Command as ``ControlDown()`` and Control only as
    ``RawControlDown()`` — ``MetaDown()`` stays False there (wxPython 4.3), so Control+R
    used to arrive as a plain ``r``."""
    if wx.Platform == "__WXMSW__":
        return False
    if wx.Platform == "__WXMAC__":
        return evt.RawControlDown() or evt.MetaDown()
    return evt.MetaDown()


def key_from_event(evt: wx.KeyEvent) -> str | None:
    """Normalised key string, or None for modifier-only presses and AltGr characters."""
    code = evt.GetKeyCode()
    if code in _MODIFIER_CODES:
        return None
    ctrl = evt.ControlDown()
    alt = evt.AltDown()
    shift = evt.ShiftDown()
    if code in _NAMED:
        main = _NAMED[code]
    elif 32 < code < 127:
        main = chr(code).lower()
    else:
        uni = evt.GetUnicodeKey()
        if uni == wx.WXK_NONE or uni <= 32:
            return None
        main = chr(uni).lower()
    # AltGr arrives as Ctrl+Alt (S6). A printable key with AltGr produces a character
    # (Polish ą, ę, ...) — never treat it as a shortcut.
    if ctrl and alt and len(main) == 1 and platform.right_alt_down():
        return None
    mods = []
    if ctrl:
        mods.append("ctrl")
    if alt:
        mods.append("alt")
    if shift:
        mods.append("shift")
    if _super_down(evt):
        mods.append("super")
    return "+".join([*mods, main])
