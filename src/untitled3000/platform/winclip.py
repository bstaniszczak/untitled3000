"""``WS_CLIPSIBLINGS`` for a child window (Windows, ctypes); import only on Windows.

A window with this style does not draw over the sibling windows above it in the z-order:
painting, scrolling (``ScrollWindow``) and Direct2D presentation are all clipped. wx has
``wxCLIP_SIBLINGS`` for it, but the flag does not reach the native window of every control
(a ``wxStyledTextCtrl`` is created without it, and setting the wx flag later changes
nothing), so the style is set on the window itself.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

GWL_STYLE = -16
WS_CLIPSIBLINGS = 0x04000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
# 64-bit user32 exports the *Ptr variants; 32-bit only the plain ones (same signature there)
_get_long = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
_get_long.argtypes = [wintypes.HWND, ctypes.c_int]
_get_long.restype = ctypes.c_ssize_t
_set_long = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
_set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_set_long.restype = ctypes.c_ssize_t


def style(hwnd: int) -> int:
    """The window style bits of ``hwnd`` (0 for no such window)."""
    return _get_long(hwnd, GWL_STYLE) & 0xFFFFFFFF if _user32.IsWindow(hwnd) else 0


def clip_siblings(hwnd: int) -> bool:
    """Give ``hwnd`` the ``WS_CLIPSIBLINGS`` style; True when it has it afterwards."""
    if not _user32.IsWindow(hwnd):
        return False
    current = _get_long(hwnd, GWL_STYLE)
    if not current & WS_CLIPSIBLINGS:
        _set_long(hwnd, GWL_STYLE, current | WS_CLIPSIBLINGS)
        # a style change takes effect for clipping after the window's frame is recomputed
        _user32.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    return bool(style(hwnd) & WS_CLIPSIBLINGS)
