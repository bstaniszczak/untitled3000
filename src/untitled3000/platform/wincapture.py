"""Capturing windows into images (Windows, ctypes): ``PrintWindow``, popup menus and the
WebView2 ``CapturePreview``. Used by ``tools/gen_screenshots.py`` (the documentation
screenshots); import only on Windows.

* :func:`print_window` — ``user32.PrintWindow`` with ``PW_RENDERFULLCONTENT``: the window
  draws itself into a memory DC, so the result does not depend on what covers it on screen
  (a blit from the screen or a ``ClientDC`` came out grey / blank). The flag also composes
  DirectComposition content (WebView2) into the image.
* :func:`menu_windows` / :func:`end_menu` — native popup menus are separate top-level
  windows of class ``#32768``, open inside a modal loop; a timer finds and captures them,
  then closes the menu. :func:`post_key` sends a key to an open menu (e.g. Up, then Right:
  the last item's submenu opens), as the keyboard would.
* :func:`capture_webview2` — ``ICoreWebView2::CapturePreview`` (PNG) through hand-written
  COM vtable calls; ``wx.html2.WebView.GetNativeBackend()`` of the Edge backend is the
  ``ICoreWebView2*``. The result arrives through a completion handler on the GUI thread
  while the event loop runs.
"""

from __future__ import annotations

import contextlib
import ctypes
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

PW_CLIENTONLY = 0x1
PW_RENDERFULLCONTENT = 0x2

MENU_CLASS = "#32768"

S_OK = 0
E_NOINTERFACE = -2147467262  # 0x80004002
STREAM_SEEK_CUR = 1
CAPTURE_FORMAT_PNG = 0  # COREWEBVIEW2_CAPTURE_PREVIEW_IMAGE_FORMAT_PNG

# ICoreWebView2 vtable: IUnknown 0-2, get_Settings 3, get_Source 4, Navigate 5,
# NavigateToString 6, 10 add/remove event pairs (7-26), AddScriptToExecuteOnDocumentCreated 27,
# RemoveScriptToExecuteOnDocumentCreated 28, ExecuteScript 29, CapturePreview 30
_CAPTURE_PREVIEW = 30
_QUERY_INTERFACE = 0
_RELEASE = 2
_STREAM_SEEK = 5  # IStream: IUnknown 0-2, Read 3, Write 4, Seek 5

IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"
IID_ICOREWEBVIEW2 = "{76ECEACB-0462-4D94-AC83-423A6793775E}"
IID_CAPTURE_PREVIEW_COMPLETED = "{697E05E9-3D8F-45FA-96F4-8FFE1EDEDAF5}"


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.PrintWindow.restype = wintypes.BOOL
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.EndMenu.argtypes = []
_user32.EndMenu.restype = wintypes.BOOL
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL

_ole32 = ctypes.WinDLL("ole32")
_ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(GUID)]
_ole32.CLSIDFromString.restype = ctypes.c_long
_ole32.CreateStreamOnHGlobal.argtypes = [
    ctypes.c_void_p,
    wintypes.BOOL,
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
_ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
_ole32.GetHGlobalFromStream.restype = ctypes.c_long

_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GetCurrentProcessId.argtypes = []
_kernel32.GetCurrentProcessId.restype = wintypes.DWORD


# -- windows --------------------------------------------------------------------------------
def print_window(hwnd: int, hdc: int, *, client_only: bool = True) -> bool:
    """Let ``hwnd`` draw itself (client area, or the whole window with its frame) into the
    device context ``hdc`` at (0, 0); True on success."""
    flags = PW_RENDERFULLCONTENT | (PW_CLIENTONLY if client_only else 0)
    return bool(_user32.PrintWindow(hwnd, hdc, flags))


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Screen rectangle ``(left, top, right, bottom)`` of ``hwnd`` in physical pixels."""
    r = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(r)):
        raise ctypes.WinError(ctypes.get_last_error())
    return r.left, r.top, r.right, r.bottom


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    _user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def menu_windows() -> list[tuple[int, tuple[int, int, int, int]]]:
    """The visible popup menus (``#32768`` windows) of this process, topmost first:
    ``(hwnd, rect)``."""
    found: list[tuple[int, tuple[int, int, int, int]]] = []
    me = _kernel32.GetCurrentProcessId()

    def visit(hwnd: int | None, _lparam: int) -> bool:
        if not hwnd or not _user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me and _class_name(hwnd) == MENU_CLASS:
            found.append((int(hwnd), window_rect(hwnd)))
        return True

    _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return found


WM_KEYDOWN = 0x0100
VIRTUAL_KEYS = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "enter": 0x0D}


def post_key(hwnd: int, key: str) -> None:
    """Post a key press (``up``, ``down``, ``left``, ``right``, ``enter``) to the open menu
    window ``hwnd``: the menu's modal loop handles it like a key on the keyboard."""
    _user32.PostMessageW(hwnd, WM_KEYDOWN, VIRTUAL_KEYS[key], 0)


def end_menu() -> None:
    """Close the popup menu this thread is showing (ends its modal loop)."""
    _user32.EndMenu()


# -- COM helpers ----------------------------------------------------------------------------
def _guid(text: str) -> GUID:
    g = GUID()
    if _ole32.CLSIDFromString(text, ctypes.byref(g)) < 0:
        raise OSError(f"bad GUID {text}")
    return g


def _same_guid(a: GUID, b: GUID) -> bool:
    return bytes(a) == bytes(b)


def _call(obj: int, slot: int, argtypes: tuple[object, ...], *args: object) -> int:
    """Call vtable entry ``slot`` of COM object ``obj`` (``this`` first); the HRESULT."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)  # pyright: ignore[reportArgumentType]
    return int(proto(vtbl[slot])(obj, *args))


def _release(obj: int) -> None:
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(obj)


_QI = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
)
_REF = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_INVOKE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_long)


class _HandlerVtbl(ctypes.Structure):
    _fields_ = [("qi", _QI), ("add_ref", _REF), ("release", _REF), ("invoke", _INVOKE)]


class _HandlerObject(ctypes.Structure):
    _fields_ = [("vtbl", ctypes.POINTER(_HandlerVtbl))]


class _CompletedHandler:
    """``ICoreWebView2CapturePreviewCompletedHandler`` implemented with ctypes callbacks.

    WebView2 may call ``Release`` after ``Invoke`` returns, so instances stay referenced in
    :data:`_LIVE` for the life of the process (a handful per screenshot run)."""

    def __init__(self, on_invoke: Callable[[int], None]) -> None:
        self._on_invoke = on_invoke
        self._iids = (_guid(IID_IUNKNOWN), _guid(IID_CAPTURE_PREVIEW_COMPLETED))
        self._vtbl = _HandlerVtbl(
            _QI(self._qi), _REF(lambda this: 1), _REF(lambda this: 1), _INVOKE(self._invoke)
        )
        self.obj = _HandlerObject(ctypes.pointer(self._vtbl))
        _LIVE.append(self)

    @property
    def address(self) -> int:
        return ctypes.addressof(self.obj)

    def _qi(self, this: int, riid: Any, ppv: Any) -> int:
        if any(_same_guid(riid.contents, iid) for iid in self._iids):
            ppv[0] = this
            return S_OK
        ppv[0] = None
        return E_NOINTERFACE

    def _invoke(self, this: int, hr: int) -> int:
        with contextlib.suppress(Exception):  # never let an exception cross the COM boundary
            self._on_invoke(hr)
        return S_OK


_LIVE: list[_CompletedHandler] = []


def _stream_bytes(stream: int) -> bytes:
    """What was written to an HGLOBAL stream (from its start to the current position)."""
    size = ctypes.c_ulonglong()
    hr = _call(
        stream,
        _STREAM_SEEK,
        (ctypes.c_longlong, wintypes.DWORD, ctypes.POINTER(ctypes.c_ulonglong)),
        0,
        STREAM_SEEK_CUR,
        ctypes.byref(size),
    )
    if hr < 0:
        raise OSError(f"IStream::Seek failed: HRESULT {hr & 0xFFFFFFFF:#010x}")
    hglobal = ctypes.c_void_p()
    if _ole32.GetHGlobalFromStream(stream, ctypes.byref(hglobal)) < 0:
        raise OSError("GetHGlobalFromStream failed")
    ptr = _kernel32.GlobalLock(hglobal)
    if not ptr:
        raise OSError("GlobalLock failed")
    try:
        return ctypes.string_at(ptr, size.value)
    finally:
        _kernel32.GlobalUnlock(hglobal)


def capture_webview2(core_webview2: int, done: Callable[[bytes | None], None]) -> bool:
    """Start ``ICoreWebView2::CapturePreview`` (PNG of the visible page, physical pixels).

    ``done(png)`` runs later on the GUI thread (the event loop must run), with ``None`` when
    the capture failed. Returns False — and never calls ``done`` — when it could not start
    (not an ``ICoreWebView2``, COM error)."""
    if not core_webview2:
        return False
    iface = ctypes.c_void_p()
    hr = _call(
        core_webview2,
        _QUERY_INTERFACE,
        (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)),
        ctypes.byref(_guid(IID_ICOREWEBVIEW2)),
        ctypes.byref(iface),
    )
    if hr < 0 or not iface.value:
        return False
    webview = int(iface.value)
    stream = ctypes.c_void_p()
    if _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(stream)) < 0 or not stream.value:
        _release(webview)
        return False
    stream_ptr = int(stream.value)

    def finished(hr: int) -> None:
        png: bytes | None = None
        try:
            if hr >= 0:
                png = _stream_bytes(stream_ptr)
        except OSError:
            png = None
        finally:
            _release(stream_ptr)
            _release(webview)
        done(png)

    handler = _CompletedHandler(finished)
    hr = _call(
        webview,
        _CAPTURE_PREVIEW,
        (ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p),
        CAPTURE_FORMAT_PNG,
        stream_ptr,
        handler.address,
    )
    if hr < 0:
        _release(stream_ptr)
        _release(webview)
        return False
    return True
