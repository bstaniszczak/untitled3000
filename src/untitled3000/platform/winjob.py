"""Windows Job Objects (ctypes) for killing a whole process tree instantly.

``taskkill /T /F`` takes ~1.8 s on Windows 11 (measured); ``TerminateJobObject`` is immediate
and also reaches grandchildren that were re-parented. Import only on Windows.

Caveat: a child is assigned to the job right after it starts, so grandchildren spawned in
that first instant escape the job (tiny race; acceptable for rg/git/LSP servers). The job is
*not* ``KILL_ON_JOB_CLOSE``: dropping it leaves processes alone (only :meth:`terminate` kills).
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

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100


class ProcessJob:
    """A job object holding one child process (and everything it spawns later)."""

    def __init__(self, pid: int) -> None:
        self._job: int | None = None
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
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
        if self._job is not None:
            _kernel32.CloseHandle(self._job)
            self._job = None

    def __del__(self) -> None:
        self.close()
