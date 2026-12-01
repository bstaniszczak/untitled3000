r"""Windows: the single-instance endpoint — a named pipe only the current user can open.

Name: ``\\.\pipe\Untitled3000-<user SID>-<logon session>-<instance id>``. Named pipes live
in one machine-wide namespace, so the name carries the user's SID and Windows session
(another user, or the same user on another desktop, gets another instance) and the
instance id (one per data folder, ``core/instance.py``).

* The owner creates the **first** pipe instance with ``FILE_FLAG_FIRST_PIPE_INSTANCE``:
  creating it is the atomic "I own the instance" test — it fails while any process has the
  name. Its DACL grants access to the current user's SID only, remote clients are rejected
  (``PIPE_REJECT_REMOTE_CLIENTS``), and a next instance is always created before a
  connected one is handled, so the name never disappears while the owner runs.
* A client opens the pipe with ``SECURITY_IDENTIFICATION`` (the server cannot act as the
  client), checks that the server process runs as the same user
  (``GetNamedPipeServerProcessId`` + the process token) and lets it take the foreground
  (``AllowSetForegroundWindow``: only a process that has the foreground — the one the user
  just started — may grant that; without it Windows only flashes the editor's taskbar
  button).

All I/O is overlapped with deadlines: a hung peer never blocks either side for long.
Import only on Windows.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

log = logging.getLogger(__name__)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

HANDLE = wintypes.HANDLE
INVALID_HANDLE_VALUE = HANDLE(-1).value

PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
FILE_FLAG_OVERLAPPED = 0x40000000
PIPE_TYPE_BYTE = 0x0
PIPE_WAIT = 0x0
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
SECURITY_SQOS_PRESENT = 0x00100000
SECURITY_IDENTIFICATION = 0x00010000
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SDDL_REVISION_1 = 1
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF
SW_RESTORE = 9

ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_BROKEN_PIPE = 109
ERROR_SEM_TIMEOUT = 121
ERROR_PIPE_BUSY = 231
ERROR_NO_DATA = 232
ERROR_MORE_DATA = 234
ERROR_PIPE_CONNECTED = 535
ERROR_IO_PENDING = 997
ERROR_OPERATION_ABORTED = 995

_CHUNK = 65536


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", HANDLE),
    ]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]


_LPOV = ctypes.POINTER(_Overlapped)
_kernel32.CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(_SecurityAttributes),
]
_kernel32.CreateNamedPipeW.restype = HANDLE
_kernel32.ConnectNamedPipe.argtypes = [HANDLE, _LPOV]
_kernel32.ConnectNamedPipe.restype = wintypes.BOOL
_kernel32.DisconnectNamedPipe.argtypes = [HANDLE]
_kernel32.DisconnectNamedPipe.restype = wintypes.BOOL
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    HANDLE,
]
_kernel32.CreateFileW.restype = HANDLE
_kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_kernel32.WaitNamedPipeW.restype = wintypes.BOOL
_kernel32.ReadFile.argtypes = [HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, _LPOV]
_kernel32.ReadFile.restype = wintypes.BOOL
_kernel32.WriteFile.argtypes = [HANDLE, wintypes.LPCVOID, wintypes.DWORD, wintypes.LPDWORD, _LPOV]
_kernel32.WriteFile.restype = wintypes.BOOL
_kernel32.GetOverlappedResult.argtypes = [HANDLE, _LPOV, wintypes.LPDWORD, wintypes.BOOL]
_kernel32.GetOverlappedResult.restype = wintypes.BOOL
_kernel32.CancelIoEx.argtypes = [HANDLE, _LPOV]
_kernel32.CancelIoEx.restype = wintypes.BOOL
_kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = HANDLE
_kernel32.SetEvent.argtypes = [HANDLE]
_kernel32.SetEvent.restype = wintypes.BOOL
_kernel32.ResetEvent.argtypes = [HANDLE]
_kernel32.ResetEvent.restype = wintypes.BOOL
_kernel32.WaitForMultipleObjects.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(HANDLE),
    wintypes.BOOL,
    wintypes.DWORD,
]
_kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
_kernel32.WaitForSingleObject.argtypes = [HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.CloseHandle.argtypes = [HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.GetNamedPipeServerProcessId.argtypes = [HANDLE, wintypes.PULONG]
_kernel32.GetNamedPipeServerProcessId.restype = wintypes.BOOL
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = HANDLE
_kernel32.GetCurrentProcess.argtypes = []
_kernel32.GetCurrentProcess.restype = HANDLE
_kernel32.GetCurrentProcessId.argtypes = []
_kernel32.GetCurrentProcessId.restype = wintypes.DWORD
_kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, wintypes.LPDWORD]
_kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
_kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
_kernel32.LocalFree.restype = wintypes.HLOCAL
_advapi32.OpenProcessToken.argtypes = [HANDLE, wintypes.DWORD, ctypes.POINTER(HANDLE)]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.GetTokenInformation.argtypes = [
    HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPDWORD,
]
_advapi32.GetTokenInformation.restype = wintypes.BOOL
_advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
_advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.LPVOID),
    wintypes.PULONG,
]
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
_user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
_user32.AllowSetForegroundWindow.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL


def _error(what: str) -> OSError:
    code = ctypes.get_last_error()
    return ctypes.WinError(code, f"{what}: {ctypes.FormatError(code)}")


# -- identity -----------------------------------------------------------------------------------
def _token_sid(process: int) -> str:
    token = HANDLE()
    if not _advapi32.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
        raise _error("OpenProcessToken")
    try:
        size = wintypes.DWORD()
        _advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not _advapi32.GetTokenInformation(
            token, TOKEN_USER_CLASS, buf, size.value, ctypes.byref(size)
        ):
            raise _error("GetTokenInformation")
        user = _SidAndAttributes.from_buffer(buf)
        text = wintypes.LPWSTR()
        if not _advapi32.ConvertSidToStringSidW(user.Sid, ctypes.byref(text)):
            raise _error("ConvertSidToStringSidW")
        try:
            return str(text.value)
        finally:
            _kernel32.LocalFree(ctypes.cast(text, wintypes.HLOCAL))
    finally:
        _kernel32.CloseHandle(token)


_own_sid: str | None = None


def current_user_sid() -> str:
    """``S-1-5-21-…`` of the user this process runs as."""
    global _own_sid
    if _own_sid is None:
        _own_sid = _token_sid(_kernel32.GetCurrentProcess())
    return _own_sid


def process_user_sid(pid: int) -> str | None:
    """The SID process ``pid`` runs as; ``None`` when it cannot be asked (gone, elevated)."""
    proc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        return None
    try:
        return _token_sid(proc)
    except OSError:
        return None
    finally:
        _kernel32.CloseHandle(proc)


def pipe_name(instance: str) -> str:
    session = wintypes.DWORD()
    if not _kernel32.ProcessIdToSessionId(_kernel32.GetCurrentProcessId(), ctypes.byref(session)):
        session.value = 0
    return rf"\\.\pipe\Untitled3000-{current_user_sid()}-{session.value}-{instance}"


# -- overlapped I/O helpers ---------------------------------------------------------------------
class _Io:
    """One overlapped operation's event + OVERLAPPED, reused for a handle's operations."""

    def __init__(self) -> None:
        self.event = _kernel32.CreateEventW(None, True, False, None)
        if not self.event:
            raise _error("CreateEventW")
        self.ov = _Overlapped()

    def reset(self) -> _Overlapped:
        _kernel32.ResetEvent(self.event)
        self.ov = _Overlapped()
        self.ov.hEvent = self.event
        return self.ov

    def close(self) -> None:
        if self.event:
            _kernel32.CloseHandle(self.event)
            self.event = None

    def finish(self, handle: int, ok: bool, deadline: float, stop: int | None = None) -> int:
        """Wait for the operation just started (``ok`` = its return value) until
        ``deadline`` (``time.monotonic``) or ``stop`` is set; bytes transferred. Raises
        ``TimeoutError`` / ``OSError`` (the operation is cancelled first)."""
        if not ok:
            err = ctypes.get_last_error()
            if err not in (ERROR_IO_PENDING, ERROR_MORE_DATA):
                raise ctypes.WinError(err)
        handles = [self.event] if stop is None else [self.event, stop]
        arr = (HANDLE * len(handles))(*handles)
        while True:
            left = deadline - time.monotonic()
            wait_ms = INFINITE if deadline == float("inf") else max(0, int(left * 1000))
            r = _kernel32.WaitForMultipleObjects(len(handles), arr, False, wait_ms)
            if r == WAIT_OBJECT_0:
                break
            _kernel32.CancelIoEx(handle, ctypes.byref(self.ov))
            n = wintypes.DWORD()
            _kernel32.GetOverlappedResult(handle, ctypes.byref(self.ov), ctypes.byref(n), True)
            if r == WAIT_TIMEOUT:
                raise TimeoutError("pipe operation timed out")
            raise InterruptedError("stopped")
        n = wintypes.DWORD()
        if not _kernel32.GetOverlappedResult(handle, ctypes.byref(self.ov), ctypes.byref(n), False):
            err = ctypes.get_last_error()
            if err != ERROR_MORE_DATA:
                raise ctypes.WinError(err)
        return int(n.value)


def _read_message(handle: int, io: _Io, max_bytes: int, deadline: float) -> bytes:
    """Bytes up to and including the first ``\\n`` (or up to the peer closing)."""
    data = bytearray()
    buf = ctypes.create_string_buffer(_CHUNK)
    while b"\n" not in data:
        ov = io.reset()
        ok = _kernel32.ReadFile(handle, buf, _CHUNK, None, ctypes.byref(ov))
        try:
            n = io.finish(handle, ok, deadline)
        except OSError as e:
            if getattr(e, "winerror", None) in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                break  # the peer closed
            raise
        if n == 0:
            break
        data += buf.raw[:n]
        if len(data) > max_bytes:
            raise ValueError(f"message larger than {max_bytes} bytes")
    return bytes(data)


def _write_all(handle: int, io: _Io, data: bytes, deadline: float) -> None:
    view = memoryview(data)
    while view:
        ov = io.reset()
        chunk = bytes(view[:_CHUNK])
        ok = _kernel32.WriteFile(handle, chunk, len(chunk), None, ctypes.byref(ov))
        n = io.finish(handle, ok, deadline)
        view = view[n:]


# -- server -------------------------------------------------------------------------------------
class PipeServer:
    """The owned instance: the first pipe instance and a listener thread (after
    :meth:`serve`)."""

    READ_TIMEOUT_S = 5.0

    def __init__(self, name: str, handle: int, max_bytes: int, sd: int) -> None:
        self.name = name
        self._handle = handle  # the instance waiting for the next client
        self._max = max_bytes
        self._sd = sd  # security descriptor (LocalAlloc'd), kept for the next instances
        self._stop = _kernel32.CreateEventW(None, True, False, None)
        self._thread: threading.Thread | None = None

    @classmethod
    def claim(cls, name: str, max_bytes: int) -> PipeServer | None:
        sd = wintypes.LPVOID()
        sddl = f"D:P(A;;GA;;;{current_user_sid()})"  # protected DACL: this user only
        if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, SDDL_REVISION_1, ctypes.byref(sd), None
        ):
            raise _error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
        handle = _create(name, sd.value or 0, first=True)
        if handle is None:
            _kernel32.LocalFree(ctypes.cast(sd, wintypes.HLOCAL))
            return None
        return cls(name, handle, max_bytes, sd.value or 0)

    def serve(self, handler: Callable[[bytes], bytes]) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, args=(handler,), name="u3k-instance", daemon=True
            )
            self._thread.start()

    def _loop(self, handler: Callable[[bytes], bytes]) -> None:
        io = _Io()
        try:
            while True:
                h = self._handle
                ov = io.reset()
                ok = _kernel32.ConnectNamedPipe(h, ctypes.byref(ov))
                if not ok and ctypes.get_last_error() == ERROR_PIPE_CONNECTED:
                    pass  # a client came between CreateNamedPipe and now
                else:
                    try:
                        io.finish(h, ok, float("inf"), stop=self._stop)
                    except InterruptedError:
                        return
                    except OSError as e:
                        log.warning("instance pipe: connect failed: %s", e)
                        _kernel32.DisconnectNamedPipe(h)
                        continue
                nxt = _create(self.name, self._sd, first=False)  # the name never goes away
                if nxt is None:
                    log.error("instance pipe: cannot create the next instance")
                    return
                self._handle = nxt
                threading.Thread(
                    target=self._serve_one,
                    args=(h, handler),
                    name="u3k-instance-client",
                    daemon=True,
                ).start()
        finally:
            io.close()

    def _serve_one(self, h: int, handler: Callable[[bytes], bytes]) -> None:
        io = _Io()
        try:
            deadline = time.monotonic() + self.READ_TIMEOUT_S
            try:
                data = _read_message(h, io, self._max, deadline)
            except (OSError, ValueError) as e:
                log.warning("instance pipe: bad request: %s", e)
                return
            reply = handler(data)
            _write_all(h, io, reply, time.monotonic() + self.READ_TIMEOUT_S)
            # DisconnectNamedPipe would drop a reply the client has not read yet: wait
            # (briefly) for the client to hang up first
            with contextlib.suppress(OSError, ValueError):
                _read_message(h, io, self._max, time.monotonic() + 1.0)
        except Exception:
            log.exception("instance pipe: request failed")
        finally:
            io.close()
            _kernel32.DisconnectNamedPipe(h)
            _kernel32.CloseHandle(h)

    def close(self) -> None:
        if self._stop:
            _kernel32.SetEvent(self._stop)
        if self._thread is not None:
            self._thread.join(2.0)
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = 0
        if self._stop:
            _kernel32.CloseHandle(self._stop)
            self._stop = None


def _create(name: str, sd: int, *, first: bool) -> int | None:
    sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
    mode = PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED
    if first:
        mode |= FILE_FLAG_FIRST_PIPE_INSTANCE
    h = _kernel32.CreateNamedPipeW(
        name,
        mode,
        PIPE_TYPE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
        PIPE_UNLIMITED_INSTANCES,
        _CHUNK,
        _CHUNK,
        0,
        ctypes.byref(sa),
    )
    if not h or h == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED:  # the name exists: another process owns it
            return None
        raise ctypes.WinError(err, f"CreateNamedPipeW: {ctypes.FormatError(err)}")
    return int(h)


# -- client -------------------------------------------------------------------------------------
class NoServer(OSError):
    """Nobody has the pipe (the owner exited meanwhile)."""


def send(
    name: str, data: bytes, *, max_bytes: int, connect_timeout: float, reply_timeout: float
) -> bytes:
    """Send ``data`` to the owner of ``name`` and return its reply (up to ``\\n``).

    Raises :class:`NoServer` when the pipe does not exist, ``TimeoutError`` when the owner
    does not accept or answer in time, ``PermissionError`` when the pipe's server runs as
    another user, ``OSError`` otherwise."""
    start = time.monotonic()
    connect_by = start + connect_timeout
    while True:
        h = _kernel32.CreateFileW(
            name,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION,
            None,
        )
        if h and h != INVALID_HANDLE_VALUE:
            break
        err = ctypes.get_last_error()
        if err == ERROR_FILE_NOT_FOUND:
            raise NoServer(err, "no editor owns the instance")
        if err != ERROR_PIPE_BUSY:
            raise ctypes.WinError(err, f"CreateFileW: {ctypes.FormatError(err)}")
        left = connect_by - time.monotonic()
        if left <= 0:
            raise TimeoutError("the running editor does not accept connections")
        _kernel32.WaitNamedPipeW(name, max(1, int(left * 1000)))
    io = _Io()
    try:
        pid = wintypes.ULONG()
        if not _kernel32.GetNamedPipeServerProcessId(h, ctypes.byref(pid)):
            raise _error("GetNamedPipeServerProcessId")
        if process_user_sid(pid.value) != current_user_sid():
            raise PermissionError(f"the instance pipe is served by another user (pid {pid.value})")
        # we were just started by the user: hand our right to take the foreground over
        _user32.AllowSetForegroundWindow(pid.value)
        deadline = start + connect_timeout + reply_timeout
        _write_all(h, io, data, deadline)
        return _read_message(h, io, max_bytes, deadline)
    finally:
        io.close()
        _kernel32.CloseHandle(h)


# -- foreground ---------------------------------------------------------------------------------
def bring_to_front(hwnd: int) -> bool:
    """Restore ``hwnd`` if minimised and make it the foreground window (allowed when the
    process that asked us called ``AllowSetForegroundWindow``)."""
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(_user32.SetForegroundWindow(hwnd))
