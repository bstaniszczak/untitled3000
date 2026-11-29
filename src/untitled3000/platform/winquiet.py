"""Top-level windows without a taskbar button (Windows, ctypes); import only on Windows.

Used by the GUI tests' quiet windows (``tests/ui/conftest.py``), never by the editor itself.

The shell gives a visible top-level window a taskbar button (and an Alt+Tab entry) when it
has no owner or has ``WS_EX_APPWINDOW``. :func:`hide_from_taskbar` gives the window a hidden
owner and drops ``WS_EX_APPWINDOW`` — the hidden-owner trick wx itself uses for
``wxFRAME_NO_TASKBAR``, which wx applies only when it creates the window. Unlike
``WS_EX_TOOLWINDOW`` it leaves the frame (caption height, client size) as it is. Call it
before the window is first shown: the shell decides about the button when it appears.

The owner is a never-shown ``STATIC`` popup of the calling thread (the GUI thread: an owner
on another thread would join the two threads' input queues). It lives until the process
ends; Windows destroys owned windows with their owner, so it is never destroyed early.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8  # of a top-level window: its owner
GW_OWNER = 4
WS_POPUP = 0x80000000
WS_EX_APPWINDOW = 0x00040000

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
_user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetWindow.restype = wintypes.HWND
# 64-bit user32 exports the *Ptr variants; 32-bit only the plain ones (same signature there)
_get_long = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
_get_long.argtypes = [wintypes.HWND, ctypes.c_int]
_get_long.restype = ctypes.c_ssize_t
_set_long = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
_set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_set_long.restype = ctypes.c_ssize_t

_owner = 0


def hidden_window(ex_style: int = 0) -> int:
    """A new never-shown popup window of the calling thread (class ``STATIC``, no own window
    class needed); the caller destroys it with :func:`destroy`."""
    title = "Untitled 3000 test window"
    hwnd = _user32.CreateWindowExW(
        ex_style, "STATIC", title, WS_POPUP, 0, 0, 0, 0, None, None, None, None
    )
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(hwnd)


def destroy(hwnd: int) -> None:
    _user32.DestroyWindow(hwnd)


def owner_of(hwnd: int) -> int:
    return int(_user32.GetWindow(hwnd, GW_OWNER) or 0)


def ex_style(hwnd: int) -> int:
    return int(_get_long(hwnd, GWL_EXSTYLE))


def hidden_owner() -> int:
    """The process's hidden owner window (created on first use, on the calling thread)."""
    global _owner
    if not _owner or not _user32.IsWindow(_owner):
        _owner = hidden_window()
    return _owner


def hide_from_taskbar(hwnd: int) -> bool:
    """Own ``hwnd`` by the hidden window and drop ``WS_EX_APPWINDOW``; True when it worked."""
    if not hwnd or not _user32.IsWindow(hwnd):
        return False
    owner = hidden_owner()
    style = ex_style(hwnd)
    if style & WS_EX_APPWINDOW:
        _set_long(hwnd, GWL_EXSTYLE, style & ~WS_EX_APPWINDOW)
    _set_long(hwnd, GWLP_HWNDPARENT, owner)
    return owner_of(hwnd) == owner and not ex_style(hwnd) & WS_EX_APPWINDOW
