"""Font faces that exist on this OS.

The defaults (``editor.font_face`` = Consolas, Segoe UI for our own drawn lists) are Windows
fonts. Asking GTK / Cocoa for a family that is not installed silently gives the default
*proportional* font — an editor in DejaVu Sans. So outside Windows a missing face is replaced
by the first installed monospace font of :data:`MONO_FALLBACKS` (or the system's fixed font),
and the UI face is the system's default GUI font.

On Windows the faces are returned unchanged (no font enumeration at startup: both fonts ship
with every Windows 10/11).
"""

from __future__ import annotations

from functools import cache

import wx

from untitled3000.platform import IS_WINDOWS

WINDOWS_UI_FACE = "Segoe UI"
WINDOWS_MONO_FACE = "Consolas"

#: Tried in order when the configured editor font is not installed (macOS, then Linux).
MONO_FALLBACKS = (
    "Consolas",
    "Cascadia Mono",
    "SF Mono",
    "Menlo",
    "Monaco",
    "JetBrains Mono",
    "DejaVu Sans Mono",
    "Ubuntu Mono",
    "Noto Sans Mono",
    "Liberation Mono",
    "Courier New",
)


@cache
def _installed(face: str) -> bool:
    return bool(face) and bool(wx.FontEnumerator.IsValidFacename(face))


@cache
def _fallback_mono() -> str:
    for face in MONO_FALLBACKS:
        if _installed(face):
            return face
    return wx.SystemSettings.GetFont(wx.SYS_ANSI_FIXED_FONT).GetFaceName()


def mono_face(requested: str = WINDOWS_MONO_FACE) -> str:
    """``requested`` if it is installed (always on Windows), else an installed monospace."""
    if IS_WINDOWS or _installed(requested):
        return requested
    return _fallback_mono()


@cache
def ui_face() -> str:
    """Face for text we draw ourselves (palette, completion list, tab bar): Segoe UI on
    Windows, the system's GUI font elsewhere (Ubuntu / Cantarell, SF Pro)."""
    if IS_WINDOWS:
        return WINDOWS_UI_FACE
    return wx.SystemSettings.GetFont(wx.SYS_DEFAULT_GUI_FONT).GetFaceName()
