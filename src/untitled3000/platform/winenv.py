r"""The user environment of Windows (``HKCU\Environment``). Import only on Windows.

Only the ``Path`` value is read and written (``platform.UserPath``); tests never call this
module — they pass a fake ``UserPath``.
"""

from __future__ import annotations

import contextlib
import ctypes
import winreg
from ctypes import wintypes

ENVIRONMENT_KEY = "Environment"
PATH_VALUE = "Path"

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002
BROADCAST_TIMEOUT_MS = 5000

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPCWSTR,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
_user32.SendMessageTimeoutW.restype = ctypes.c_size_t


def read_user_path() -> str:
    """The user's ``Path`` as stored (variables not expanded); ``""`` when there is none."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ENVIRONMENT_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, PATH_VALUE)
    except FileNotFoundError:
        return ""
    return value if isinstance(value, str) else ""


def write_user_path(value: str) -> None:
    r"""Store the user's ``Path`` as ``REG_EXPAND_SZ`` (what Windows itself uses, so entries
    like ``%USERPROFILE%\…`` keep working); an empty value removes it. Raises ``OSError``."""
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, ENVIRONMENT_KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    ) as key:
        if value:
            winreg.SetValueEx(key, PATH_VALUE, 0, winreg.REG_EXPAND_SZ, value)
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, PATH_VALUE)


def broadcast_environment_change() -> None:
    """Tell top-level windows (Explorer among them) that the environment changed, so programs
    they start from now on get the new ``PATH``. Hung windows are skipped."""
    result = ctypes.c_size_t(0)
    _user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SETTINGCHANGE,
        0,
        ENVIRONMENT_KEY,
        SMTO_ABORTIFHUNG,
        BROADCAST_TIMEOUT_MS,
        ctypes.byref(result),
    )
