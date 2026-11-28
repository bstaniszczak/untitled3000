"""Windows helpers (ctypes). Import only on Windows."""

from __future__ import annotations

import ctypes

VK_RMENU = 0xA5

# GetDriveTypeW return values
DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetKeyState.argtypes = [ctypes.c_int]
_user32.GetKeyState.restype = ctypes.c_short

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
_kernel32.GetDriveTypeW.restype = ctypes.c_uint
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
_kernel32.CreateMutexW.restype = ctypes.c_void_p
_kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_kernel32.OpenProcess.restype = ctypes.c_void_p
_kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
_kernel32.GetExitCodeProcess.restype = ctypes.c_int
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
_kernel32.CloseHandle.restype = ctypes.c_int

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5


def right_alt_down() -> bool:
    return bool(_user32.GetKeyState(VK_RMENU) & 0x8000)


def get_drive_type(root: str) -> int:
    r"""Raw ``GetDriveTypeW`` for a root like ``C:\`` or ``\\server\share\``.

    Cheap for drive letters (answered from the local drive table). For UNC roots Windows
    reports ``DRIVE_REMOTE`` (also for ``\\wsl.localhost\<distro>``).
    """
    if not root.endswith("\\"):
        root += "\\"
    return int(_kernel32.GetDriveTypeW(root))


def create_mutex(name: str) -> int | None:
    """A named mutex held until the process exits (the handle is never closed); ``None`` if
    it could not be created."""
    return _kernel32.CreateMutexW(None, 0, name) or None


def process_alive(pid: int) -> bool:
    """Whether a process with ``pid`` is running (``OpenProcess`` + ``GetExitCodeProcess``).
    A process we may not query (another user's) counts as running."""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_uint32()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)
