"""A memory cap for every test process, so a runaway test cannot take the machine down.

On Windows the pytest process puts itself into a Job Object whose per-process committed
memory limit is ``U3K_TEST_MEMORY_LIMIT_GB`` (default 16 GB; ``0`` / ``off`` disables it);
the whole job — pytest plus every program it starts (git, language servers, WebView2,
the editor's own subprocesses inherit the job) — may use at most twice that. Above the
limit an allocation fails: Python raises ``MemoryError`` and the test fails instead of
the machine running out of commit (one runaway test reached 150 GB, 2026-12-01).

Linux / macOS: no cap here (``RLIMIT_AS`` would break WebKit, which reserves a huge
address range up front); CI runners have their own limits.
"""

from __future__ import annotations

import os
import sys
from typing import Any

ENV = "U3K_TEST_MEMORY_LIMIT_GB"
DEFAULT_GB = 16.0

_job: Any = None  # the job handle stays open for the life of the process


def limit_bytes(raw: str | None = None) -> int | None:
    """The per-process cap from ``U3K_TEST_MEMORY_LIMIT_GB`` (None = no cap)."""
    text = (os.environ.get(ENV, "") if raw is None else raw).strip().lower()
    if text in ("0", "off", "no", "false"):
        return None
    try:
        gb = float(text) if text else DEFAULT_GB
    except ValueError:
        gb = DEFAULT_GB
    return int(gb * 1024**3) if gb > 0 else None


def install() -> str | None:
    """Cap this process (and its children); returns a line for the pytest header."""
    limit = limit_bytes()
    if limit is None or sys.platform != "win32":
        return None
    try:
        _install_windows(limit)
    except OSError as e:
        return f"memory cap: not set ({e})"
    return f"memory cap: {limit / 1024**3:g} GB per process ({ENV})"


def _install_windows(limit: int) -> None:
    import ctypes
    from ctypes import wintypes

    global _job

    class Basic(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class Io(ctypes.Structure):
        _fields_ = tuple((n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob"))

    class Extended(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", Basic),
            ("IoInfo", Io),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    limit_process_memory = 0x100
    limit_job_memory = 0x200
    extended_limit_information = 9

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    k32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.GetCurrentProcess.restype = wintypes.HANDLE

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = Extended()
    info.BasicLimitInformation.LimitFlags = limit_process_memory | limit_job_memory
    info.ProcessMemoryLimit = limit
    info.JobMemoryLimit = 2 * limit
    if not k32.SetInformationJobObject(
        job, extended_limit_information, ctypes.byref(info), ctypes.sizeof(info)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    _job = job
