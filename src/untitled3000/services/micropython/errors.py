"""Exceptions of the MicroPython service (all derive from :class:`MpyError`)."""

from __future__ import annotations

import errno as _errno
import re

# MicroPython errno numbers (py/mperrno.h) are the Linux values; the host's ``errno`` module
# may differ (Windows). Same table as mpremote's ``mp_errno``.
_MP_ERRNO_NAMES: dict[int, str] = {
    1: "EPERM",
    2: "ENOENT",
    3: "ESRCH",
    4: "EINTR",
    5: "EIO",
    6: "ENXIO",
    7: "E2BIG",
    8: "ENOEXEC",
    9: "EBADF",
    10: "ECHILD",
    11: "EAGAIN",
    12: "ENOMEM",
    13: "EACCES",
    14: "EFAULT",
    15: "ENOTBLK",
    16: "EBUSY",
    17: "EEXIST",
    18: "EXDEV",
    19: "ENODEV",
    20: "ENOTDIR",
    21: "EISDIR",
    22: "EINVAL",
    23: "ENFILE",
    24: "EMFILE",
    25: "ENOTTY",
    26: "ETXTBSY",
    27: "EFBIG",
    28: "ENOSPC",
    29: "ESPIPE",
    30: "EROFS",
    31: "EMLINK",
    32: "EPIPE",
    33: "EDOM",
    34: "ERANGE",
    39: "ENOTEMPTY",
    95: "EOPNOTSUPP",
    110: "ETIMEDOUT",
    125: "ECANCELED",
}
_OSERROR_RE = re.compile(r"OSError: (?:\[Errno (\d+)\] )?(E[A-Z0-9]+|\d+)?")


class MpyError(Exception):
    """Base class: catch this to handle every MicroPython service failure."""


class NotConnected(MpyError):
    """An operation was requested while the session is not connected."""

    def __init__(self, message: str = "not connected to a MicroPython device") -> None:
        super().__init__(message)


class PortError(MpyError):
    """The serial port could not be opened (missing, busy in another program, no access)."""

    def __init__(self, port: str, reason: str) -> None:
        self.port = port
        self.reason = reason
        super().__init__(f"cannot open {port}: {reason}")


class DeviceDisconnected(MpyError):
    """The connection broke (board unplugged, reset, port closed) during or between
    operations. The session is ``disconnected`` afterwards."""


class DeviceTimeout(MpyError):
    """The board did not answer in time (busy program that ignores Ctrl+C, wrong port,
    wrong baud rate, board not running MicroPython)."""


class ProtocolError(MpyError):
    """Unexpected bytes from the board in the raw REPL protocol."""


class OperationCancelled(MpyError):
    """The awaiting task was cancelled; the board was interrupted and the REPL restored."""


class RemoteError(MpyError):
    """Code executed on the board raised an exception.

    ``traceback`` is the board's error output (MicroPython traceback text), ``exc_type`` /
    ``message`` its last line split at the first ``": "``.
    """

    def __init__(self, traceback: str, *, context: str = "") -> None:
        self.traceback = traceback.replace("\r\n", "\n").strip()
        last = self.traceback.splitlines()[-1] if self.traceback else ""
        name, _, msg = last.partition(": ")
        self.exc_type = name.strip() or "Exception"
        self.message = msg.strip()
        self.context = context
        text = last or "error on the device"
        super().__init__(f"{context}: {text}" if context else text)


class RemoteOSError(RemoteError):
    """An ``OSError`` on the board (``errno`` = host errno value when known, else the
    MicroPython number; ``errno_name`` like ``"ENOENT"``)."""

    def __init__(self, traceback: str, *, context: str = "") -> None:
        super().__init__(traceback, context=context)
        self.errno: int | None = None
        self.errno_name: str | None = None
        m = _OSERROR_RE.search(self.traceback)
        if m:
            num, tok = m.group(1), m.group(2)
            name: str | None = None
            if tok and not tok.isdigit():
                name = tok
            elif num or tok:
                name = _MP_ERRNO_NAMES.get(int(num or tok or "0"))
            self.errno_name = name
            if name is not None:
                self.errno = getattr(_errno, name, None)
            if self.errno is None and (num or (tok and tok.isdigit())):
                self.errno = int(num or tok or "0")

    @property
    def not_found(self) -> bool:
        return self.errno_name == "ENOENT"

    @property
    def exists(self) -> bool:
        return self.errno_name == "EEXIST"


def remote_error(traceback: bytes | str, *, context: str = "") -> RemoteError:
    """The right :class:`RemoteError` subclass for an error output."""
    text = traceback.decode("utf-8", "replace") if isinstance(traceback, bytes) else traceback
    if "OSError" in text:
        return RemoteOSError(text, context=context)
    return RemoteError(text, context=context)
