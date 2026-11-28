r"""Modern Windows folder picker: ``IFileOpenDialog`` with ``FOS_PICKFOLDERS`` (ctypes COM).

Minimal hand-written vtable calls (no pywin32/comtypes). The dialog is the Explorer-style
"Select Folder" window: its navigation pane shows Quick access, This PC, Network and **Linux**
(the WSL shell folder, ``\\wsl.localhost\<distro>``), and the address bar accepts typed UNC
paths. :func:`pick_folder` runs it modally on the calling (GUI) thread. Import only on
Windows.

Why not ``FOS_FORCEFILESYSTEM``: with that flag the navigation pane drops the Linux node
(measured on Windows 11 26200 — the node's shell folder ``{B2B4A4D1-…}`` is a network-provider
root, not a file system item). ``wx.DirDialog`` (wxWidgets 3.3) uses this same dialog but sets
the flag, which is why Linux was missing there. Without the flag the user can press "Select
Folder" on a virtual item (Linux, This PC): such a pick has no file system path, so the dialog
simply re-opens *inside* that item (Linux → its distributions) instead of failing.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

# --- constants -------------------------------------------------------------------------------

FOS_NOCHANGEDIR = 0x00000008
FOS_PICKFOLDERS = 0x00000020
FOS_FORCEFILESYSTEM = 0x00000040  # deliberately not used (hides the Linux node)
FOS_PATHMUSTEXIST = 0x00000800

SIGDN_FILESYSPATH = 0x80058000

COINIT_APARTMENTTHREADED = 0x2
CLSCTX_INPROC_SERVER = 0x1

S_OK = 0
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
E_INVALIDARG = -2147024809  # 0x80070057: GetDisplayName(FILESYSPATH) of a virtual item
HRESULT_CANCELLED = -2147023673  # HRESULT_FROM_WIN32(ERROR_CANCELLED) = 0x800704C7

_MAX_RESHOWS = 8  # "Select Folder" on virtual items: re-open inside them at most this often

# vtable slots: IUnknown 0-2, IModalWindow 3 (Show), IFileDialog 4-26
_RELEASE = 2
_SHOW = 3
_SET_OPTIONS = 9
_GET_OPTIONS = 10
_SET_FOLDER = 12
_SET_TITLE = 17
_GET_RESULT = 20
# IShellItem: 3 BindToHandler, 4 GetParent, 5 GetDisplayName
_GET_DISPLAY_NAME = 5


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_ole32 = ctypes.WinDLL("ole32")
_ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(GUID)]
_ole32.CLSIDFromString.restype = ctypes.c_long
_ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CoCreateInstance.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None

_shell32 = ctypes.WinDLL("shell32")
_shell32.SHCreateItemFromParsingName.argtypes = [
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_shell32.SHCreateItemFromParsingName.restype = ctypes.c_long


class FolderPickerError(OSError):
    """The native dialog could not be used (COM failure) — the caller falls back."""


def _guid(text: str) -> GUID:
    g = GUID()
    _check(_ole32.CLSIDFromString(text, ctypes.byref(g)), f"CLSIDFromString({text})")
    return g


# --- tiny COM helpers ------------------------------------------------------------------------


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise FolderPickerError(f"{what} failed: HRESULT {hr & 0xFFFFFFFF:#010x}")


def _call(obj: ctypes.c_void_p, slot: int, argtypes: tuple[object, ...], *args: object) -> int:
    """Call vtable entry ``slot`` of COM object ``obj`` (``this`` is passed first); the
    HRESULT."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)  # pyright: ignore[reportArgumentType]
    return int(proto(vtbl[slot])(obj, *args))


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(obj)


def _shell_item(path: str) -> ctypes.c_void_p | None:
    """IShellItem for ``path`` (caller releases), ``None`` if the shell cannot parse it."""
    item = ctypes.c_void_p()
    hr = _shell32.SHCreateItemFromParsingName(
        os.path.normpath(path),  # the shell wants backslashes
        None,
        ctypes.byref(_guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")),  # IID_IShellItem
        ctypes.byref(item),
    )
    return item if hr >= 0 and item else None


def _filesys_path(item: ctypes.c_void_p) -> str | None:
    """The item's file system path; ``None`` for virtual items (Linux, This PC, …)."""
    out = ctypes.c_void_p()
    hr = _call(
        item,
        _GET_DISPLAY_NAME,
        (ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)),
        SIGDN_FILESYSPATH,
        ctypes.byref(out),
    )
    if hr == E_INVALIDARG:
        return None
    _check(hr, "IShellItem::GetDisplayName")
    try:
        return ctypes.wstring_at(out.value) if out.value else None
    finally:
        _ole32.CoTaskMemFree(out)


# --- public ----------------------------------------------------------------------------------


def pick_folder(
    parent_hwnd: int | None,
    title: str = "Open Folder",
    initial: str | os.PathLike[str] | None = None,
) -> str | None:
    """Show the folder picker modally; the chosen folder's file system path, ``None`` on
    cancel. Raises :class:`FolderPickerError` when COM fails (the caller falls back).

    ``initial`` is the folder the dialog opens in (ignored if the shell cannot resolve it).
    """
    hr = _ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    if hr == RPC_E_CHANGED_MODE:  # an MTA thread: the shell dialogs need an STA
        raise FolderPickerError("the folder picker needs a single-threaded apartment")
    _check(hr, "CoInitializeEx")  # S_OK, or S_FALSE when wx already initialised COM/OLE
    dialog = ctypes.c_void_p()
    try:
        _check(
            _ole32.CoCreateInstance(
                ctypes.byref(_guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")),  # FileOpenDialog
                None,
                CLSCTX_INPROC_SERVER,
                ctypes.byref(_guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")),  # IFileOpenDialog
                ctypes.byref(dialog),
            ),
            "CoCreateInstance(FileOpenDialog)",
        )
        opts = wintypes.DWORD()
        _check(
            _call(dialog, _GET_OPTIONS, (ctypes.POINTER(wintypes.DWORD),), ctypes.byref(opts)),
            "IFileDialog::GetOptions",
        )
        flags = opts.value | FOS_PICKFOLDERS | FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR
        _check(_call(dialog, _SET_OPTIONS, (wintypes.DWORD,), flags), "SetOptions")
        _check(_call(dialog, _SET_TITLE, (wintypes.LPCWSTR,), title), "SetTitle")
        start = _shell_item(os.fspath(initial)) if initial else None
        if start is not None:
            _set_folder(dialog, start)
            _release(start)
        for _ in range(_MAX_RESHOWS):
            hr = _call(dialog, _SHOW, (wintypes.HWND,), parent_hwnd or None)
            if hr == HRESULT_CANCELLED:
                return None
            _check(hr, "IModalWindow::Show")
            result = ctypes.c_void_p()
            _check(
                _call(
                    dialog, _GET_RESULT, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(result)
                ),
                "IFileDialog::GetResult",
            )
            try:
                path = _filesys_path(result)
                if path:
                    return path
                _set_folder(dialog, result)  # a virtual item: show its contents and ask again
            finally:
                _release(result)
        return None
    finally:
        _release(dialog)
        _ole32.CoUninitialize()  # balances S_OK and S_FALSE alike


def _set_folder(dialog: ctypes.c_void_p, item: ctypes.c_void_p) -> None:
    """Open the dialog in ``item`` (the caller keeps its reference); failures are ignored."""
    _call(dialog, _SET_FOLDER, (ctypes.c_void_p,), item)
