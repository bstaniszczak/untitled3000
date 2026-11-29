"""Windows Job Objects (ctypes) for killing a whole process tree instantly.

``taskkill /T /F`` takes ~1.8 s on Windows 11 (measured); ``TerminateJobObject`` is immediate
and also reaches grandchildren that were re-parented. Import only on Windows.

Caveat: a child is assigned to the job right after it starts, so grandchildren spawned in
that first instant escape the job (tiny race; acceptable for rg/git/LSP servers). By default
the job is *not* ``KILL_ON_JOB_CLOSE``: dropping it leaves processes alone (only
:meth:`terminate` kills). ``kill_on_close=True`` (terminal processes) makes Windows kill the
tree when the handle closes — also when the editor crashes.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateJobObject.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.SetInformationJobObject.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
]
_kernel32.SetInformationJobObject.restype = wintypes.BOOL

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r_ops", "w_ops", "o_ops", "r", "w", "o")]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class ProcessJob:
    """A job object holding one child process (and everything it spawns later)."""

    def __init__(self, pid: int, *, kill_on_close: bool = False) -> None:
        self._job: int | None = None
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        if kill_on_close:
            info = _ExtendedLimits()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _kernel32.SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                err = ctypes.get_last_error()
                _kernel32.CloseHandle(job)
                raise ctypes.WinError(err)
        proc = _kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, pid)
        if not proc:
            err = ctypes.get_last_error()
            _kernel32.CloseHandle(job)
            raise ctypes.WinError(err)
        try:
            if not _kernel32.AssignProcessToJobObject(job, proc):
                err = ctypes.get_last_error()
                _kernel32.CloseHandle(job)
                raise ctypes.WinError(err)
        finally:
            _kernel32.CloseHandle(proc)
        self._job = job

    def terminate(self, exit_code: int = 1) -> bool:
        if self._job is None:
            return False
        return bool(_kernel32.TerminateJobObject(self._job, exit_code))

    def close(self) -> None:
        kernel32 = _kernel32  # None while the interpreter shuts down (module globals cleared)
        if self._job is not None and kernel32 is not None:
            kernel32.CloseHandle(self._job)
        self._job = None

    def __del__(self) -> None:
        # at interpreter exit Windows closes the handle itself (kill-on-close still applies)
        try:  # noqa: SIM105 — no contextlib here: module globals may already be gone
            self.close()
        except Exception:
            pass
