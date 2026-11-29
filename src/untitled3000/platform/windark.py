"""Live dark / light switch of the native Windows controls (ctypes). Import only on Windows.

wxWidgets' own dark mode (``wx.App.MSWEnableDarkMode``) only themes windows when they are
created, so after a theme change the existing scroll bars, trees, buttons, the title bar and
the popup menus would keep the old look until a restart. :func:`apply` redoes for every
window of the GUI thread what wx does at creation:

- ``SetPreferredAppMode`` (uxtheme ordinal 135: force dark / force light) and
  ``FlushMenuThemes`` (136) — popup menus and the defaults of new windows;
- per window ``AllowDarkModeForWindow`` (133) and ``SetWindowTheme`` with the dark or the
  light theme class of its kind (:func:`theme_for_class`) — the theme also draws the
  window's scroll bars;
- per top-level window ``DwmSetWindowAttribute(DWMWA_USE_IMMERSIVE_DARK_MODE)`` (title bar),
  then ``DrawMenuBar`` and a full redraw (non-client area included).

The ordinals are undocumented but stable since Windows 10 1809 (build 17763), the same ones
wxWidgets, Notepad++ and Windows Terminal use; when they are missing only the documented
parts run.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from typing import Any

log = logging.getLogger(__name__)

# PreferredAppMode
APP_MODE_DEFAULT = 0
APP_MODE_ALLOW_DARK = 1
APP_MODE_FORCE_DARK = 2
APP_MODE_FORCE_LIGHT = 3

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19  # Windows 10 1809

RDW_INVALIDATE = 0x0001
RDW_ERASE = 0x0004
RDW_ALLCHILDREN = 0x0080
RDW_UPDATENOW = 0x0100
RDW_FRAME = 0x0400

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_NOOWNERZORDER = 0x0200

GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_VSCROLL = 0x00200000
WS_HSCROLL = 0x00100000

#: Window classes left alone: other processes' content (WebView2 / Chromium draws its own
#: scroll bars from the page's CSS), menus (themed by the app mode), IME helpers.
SKIPPED_PREFIXES = ("Chrome_", "Intermediate D3D Window", "#32768", "IME", "MSCTFIME")

type ThemeNames = tuple[str | None, str | None]  # SetWindowTheme(sub app name, sub id list)

# class name (lower case) → (dark, light); (None, None) = the system default. Mirrors what
# wxWidgets 3.3 gives each control at creation (MSWGetDarkModeSupport).
_THEMES: dict[str, tuple[ThemeNames, ThemeNames]] = {
    "combobox": (("DarkMode_CFD", None), (None, None)),
    "comboboxex32": (("DarkMode_CFD", None), (None, None)),
    "sysheader32": (("DarkMode_ItemsView", None), (None, None)),
    "systreeview32": (("DarkMode_Explorer", None), (None, None)),
    "syslistview32": (("DarkMode_Explorer", None), ("Explorer", None)),
    # only the id works for the status bar (a name breaks its text colour)
    "msctls_statusbar32": ((None, "ExplorerStatusBar"), (None, None)),
}
_DEFAULT_THEMES: tuple[ThemeNames, ThemeNames] = (("DarkMode_Explorer", None), (None, None))


def theme_for_class(class_name: str, dark: bool) -> ThemeNames:
    """The ``SetWindowTheme`` arguments for a window of ``class_name``: ``DarkMode_Explorer``
    (scroll bars, buttons, edits, the Scintilla editor, wx panels …) or a control-specific
    dark theme; in light mode the system default, except list views, which wx gives the
    ``Explorer`` look (a ``wx.TR_TWIST_BUTTONS`` tree would want it too — none here)."""
    dark_theme, light_theme = _THEMES.get(class_name.lower(), _DEFAULT_THEMES)
    return dark_theme if dark else light_theme


def skipped(class_name: str) -> bool:
    return class_name.startswith(SKIPPED_PREFIXES)


class _Api:
    """The Win32 entry points, resolved once."""

    def __init__(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        uxtheme = ctypes.WinDLL("uxtheme", use_last_error=True)
        self.enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.EnumThreadWindows = user32.EnumThreadWindows
        self.EnumThreadWindows.argtypes = [wintypes.DWORD, self.enum_proc, wintypes.LPARAM]
        self.EnumThreadWindows.restype = wintypes.BOOL
        self.EnumChildWindows = user32.EnumChildWindows
        self.EnumChildWindows.argtypes = [wintypes.HWND, self.enum_proc, wintypes.LPARAM]
        self.EnumChildWindows.restype = wintypes.BOOL
        self.GetClassNameW = user32.GetClassNameW
        self.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.GetClassNameW.restype = ctypes.c_int
        self.GetWindowLongW = user32.GetWindowLongW
        self.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.GetWindowLongW.restype = wintypes.LONG
        self.RedrawWindow = user32.RedrawWindow
        self.RedrawWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, ctypes.c_uint]
        self.RedrawWindow.restype = wintypes.BOOL
        self.SetWindowPos = user32.SetWindowPos
        self.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        self.SetWindowPos.restype = wintypes.BOOL
        self.DrawMenuBar = user32.DrawMenuBar
        self.DrawMenuBar.argtypes = [wintypes.HWND]
        self.DrawMenuBar.restype = wintypes.BOOL
        self.GetCurrentThreadId = kernel32.GetCurrentThreadId
        self.GetCurrentThreadId.restype = wintypes.DWORD
        self.SetWindowTheme = uxtheme.SetWindowTheme
        self.SetWindowTheme.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        self.SetWindowTheme.restype = ctypes.c_long
        self.AllowDarkModeForWindow = _ordinal(
            uxtheme, 133, ctypes.c_bool, wintypes.HWND, ctypes.c_bool
        )
        self.SetPreferredAppMode = _ordinal(uxtheme, 135, ctypes.c_int, ctypes.c_int)
        self.FlushMenuThemes = _ordinal(uxtheme, 136, None)
        self.RefreshImmersiveColorPolicyState = _ordinal(uxtheme, 104, None)
        try:
            dwmapi = ctypes.WinDLL("dwmapi")
            self.DwmSetWindowAttribute = dwmapi.DwmSetWindowAttribute
            self.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            self.DwmSetWindowAttribute.restype = ctypes.c_long
        except OSError:
            self.DwmSetWindowAttribute = None


def _ordinal(dll: ctypes.WinDLL, ordinal: int, restype: Any, *argtypes: Any) -> Any:
    """An export of ``dll`` by ordinal, ``None`` when the system does not have it (Windows
    older than 10 1809)."""
    if sys.getwindowsversion().build < 17763:  # pyright: ignore[reportAttributeAccessIssue]
        return None
    try:
        fn = dll[ordinal]  # pyright: ignore[reportArgumentType]  (ordinals are allowed)
    except (AttributeError, OSError):
        return None
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


_api: _Api | None = None


def _get_api() -> _Api:
    global _api
    if _api is None:
        _api = _Api()
    return _api


def class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _get_api().GetClassNameW(hwnd, buf, 256)
    return buf.value


def thread_windows() -> list[int]:
    """The top-level windows of the calling thread (frames, dialogs, popups, tool tips)."""
    api = _get_api()
    found: list[int] = []

    @api.enum_proc
    def collect(hwnd: int, _lparam: int) -> bool:
        found.append(hwnd)
        return True

    api.EnumThreadWindows(api.GetCurrentThreadId(), collect, 0)
    return found


def child_windows(hwnd: int) -> list[int]:
    """All descendants of ``hwnd`` (``EnumChildWindows`` recurses), hidden ones included —
    native children wx does not know (a list's header, a combo box's edit) as well."""
    api = _get_api()
    found: list[int] = []

    @api.enum_proc
    def collect(child: int, _lparam: int) -> bool:
        found.append(child)
        return True

    api.EnumChildWindows(hwnd, collect, 0)
    return found


def set_app_mode(dark: bool) -> None:
    """Force the process' preferred app mode (popup menus, new windows' defaults)."""
    api = _get_api()
    if api.SetPreferredAppMode is None:
        return
    api.SetPreferredAppMode(APP_MODE_FORCE_DARK if dark else APP_MODE_FORCE_LIGHT)
    if api.RefreshImmersiveColorPolicyState is not None:
        api.RefreshImmersiveColorPolicyState()
    if api.FlushMenuThemes is not None:
        api.FlushMenuThemes()


def theme_window(hwnd: int, dark: bool) -> bool:
    """Dark / light theme for one window; False when it is skipped."""
    name = class_name(hwnd)
    if not name or skipped(name):
        return False
    api = _get_api()
    if api.AllowDarkModeForWindow is not None:
        api.AllowDarkModeForWindow(hwnd, dark)
    sub_app, sub_id = theme_for_class(name, dark)
    api.SetWindowTheme(hwnd, sub_app, sub_id)  # sends WM_THEMECHANGED
    if api.GetWindowLongW(hwnd, GWL_STYLE) & (WS_VSCROLL | WS_HSCROLL):
        # the scroll bars live in the non-client area: recompute and repaint it
        api.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE
            | SWP_NOSIZE
            | SWP_NOZORDER
            | SWP_NOACTIVATE
            | SWP_NOOWNERZORDER
            | SWP_FRAMECHANGED,
        )
    return True


def set_title_bar(hwnd: int, dark: bool) -> None:
    api = _get_api()
    if api.DwmSetWindowAttribute is None:
        return
    value = wintypes.BOOL(1 if dark else 0)
    size = ctypes.sizeof(value)
    hr = api.DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(value), size)
    if hr != 0:
        api.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ctypes.byref(value), size
        )


def apply(dark: bool) -> int:
    """Switch every window of the GUI thread (call on it) to dark / light native controls;
    returns how many windows were themed."""
    api = _get_api()
    set_app_mode(dark)
    count = 0
    for top in thread_windows():
        name = class_name(top)
        if skipped(name):
            continue
        is_child = api.GetWindowLongW(top, GWL_STYLE) & WS_CHILD
        if not is_child:
            set_title_bar(top, dark)
        if theme_window(top, dark):
            count += 1
        for child in child_windows(top):
            if theme_window(child, dark):
                count += 1
        if not is_child:
            api.DrawMenuBar(top)
        api.RedrawWindow(top, None, None, RDW_INVALIDATE | RDW_ERASE | RDW_FRAME | RDW_ALLCHILDREN)
    log.debug("native %s mode applied to %d windows", "dark" if dark else "light", count)
    return count
