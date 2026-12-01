"""Linux / macOS: the single-instance endpoint — a Unix socket in a private folder.

Folder: ``$XDG_RUNTIME_DIR/untitled3000`` (Linux, when set) or ``<tmp>/untitled3000-<uid>``
(macOS: ``$TMPDIR`` is already per user). It must be a real folder (no symbolic link) owned
by the current user with mode 0700 — created that way, or tightened when ours; another
owner is refused (someone squatting in ``/tmp``), so nobody else can reach or plant the
socket.

In it, per instance id (``core/instance.py``): ``<id>.lock`` — an exclusive ``flock`` held
for the owner's lifetime; taking it is the atomic "I own the instance" test, and the kernel
drops it when the owner dies, so a crash never leaves a stale owner — and ``<id>.sock``,
which a new owner replaces (a stale socket of a crashed owner is simply unlinked).
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import select
import socket
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

#: ``sockaddr_un.sun_path`` is 104 bytes on macOS, 108 on Linux (incl. the NUL)
_MAX_SOCKET_PATH = 100


def runtime_dir(base: Path | None = None) -> Path:
    """The private folder for the endpoint (created / checked; raises ``OSError``)."""
    uid = os.getuid()
    if base is None:
        xdg = os.environ.get("XDG_RUNTIME_DIR")
        if xdg and os.path.isdir(xdg):
            base = Path(xdg) / "untitled3000"
        else:
            base = Path(tempfile.gettempdir()) / f"untitled3000-{uid}"
        if len(os.fsencode(base)) > _MAX_SOCKET_PATH - 22:
            base = Path("/tmp") / f"untitled3000-{uid}"
    with contextlib.suppress(FileExistsError):
        base.mkdir(mode=0o700)
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"{base} is not a folder")
    if st.st_uid != uid:
        raise PermissionError(f"{base} belongs to another user (uid {st.st_uid})")
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(base, 0o700)
    return base


class SocketServer:
    """The owned instance: the lock, the listening socket and (after :meth:`serve`) the
    listener thread."""

    READ_TIMEOUT_S = 5.0

    def __init__(self, path: Path, sock: socket.socket, lock_fd: int, max_bytes: int) -> None:
        self.path = path
        self._sock = sock
        self._lock_fd = lock_fd
        self._max = max_bytes
        self._ino = os.stat(path).st_ino
        self._wake_r, self._wake_w = os.pipe()
        self._thread: threading.Thread | None = None

    @classmethod
    def claim(cls, instance: str, max_bytes: int, base: Path | None = None) -> SocketServer | None:
        d = runtime_dir(base)
        lock = d / f"{instance}.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        except OSError:
            os.close(fd)
            raise
        path = d / f"{instance}.sock"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()  # a crashed owner's socket: the lock says nobody serves it
            sock.bind(os.fspath(path))
            os.chmod(path, 0o600)
            sock.listen(16)
        except OSError:
            sock.close()
            os.close(fd)
            raise
        return cls(path, sock, fd, max_bytes)

    def serve(self, handler: Callable[[bytes], bytes]) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, args=(handler,), name="u3k-instance", daemon=True
            )
            self._thread.start()

    def _loop(self, handler: Callable[[bytes], bytes]) -> None:
        while True:
            try:
                ready, _, _ = select.select([self._sock, self._wake_r], [], [])
            except OSError:
                return
            if self._wake_r in ready:
                return
            try:
                conn, _addr = self._sock.accept()
            except OSError as e:
                log.warning("instance socket: accept failed: %s", e)
                continue
            threading.Thread(
                target=self._serve_one,
                args=(conn, handler),
                name="u3k-instance-client",
                daemon=True,
            ).start()

    def _serve_one(self, conn: socket.socket, handler: Callable[[bytes], bytes]) -> None:
        with conn:
            try:
                data = _read_message(conn, self._max, time.monotonic() + self.READ_TIMEOUT_S)
            except (OSError, ValueError) as e:
                log.warning("instance socket: bad request: %s", e)
                return
            try:
                reply = handler(data)
                conn.settimeout(self.READ_TIMEOUT_S)
                conn.sendall(reply)
                conn.shutdown(socket.SHUT_WR)
                with contextlib.suppress(OSError, ValueError):  # let the client hang up first
                    _read_message(conn, self._max, time.monotonic() + 1.0)
            except Exception:
                log.exception("instance socket: request failed")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.write(self._wake_w, b"x")
        if self._thread is not None:
            self._thread.join(2.0)
        self._sock.close()
        with contextlib.suppress(OSError):
            if os.stat(self.path).st_ino == self._ino:  # still ours, not a successor's
                self.path.unlink()
        for fd in (self._wake_r, self._wake_w, self._lock_fd):  # closing releases the lock
            with contextlib.suppress(OSError):
                os.close(fd)


def _read_message(conn: socket.socket, max_bytes: int, deadline: float) -> bytes:
    data = bytearray()
    while b"\n" not in data:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("socket read timed out")
        conn.settimeout(left)
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > max_bytes:
            raise ValueError(f"message larger than {max_bytes} bytes")
    return bytes(data)


class NoServer(OSError):
    """Nobody serves the socket (the owner exited meanwhile)."""


def send(
    instance: str,
    data: bytes,
    *,
    max_bytes: int,
    connect_timeout: float,
    reply_timeout: float,
    base: Path | None = None,
) -> bytes:
    """Send ``data`` to the owner and return its reply (up to ``\\n``).

    Raises :class:`NoServer` when nobody holds the lock, ``TimeoutError`` when the owner
    does not accept or answer in time, ``PermissionError`` for a socket of another user."""
    d = runtime_dir(base)
    path = d / f"{instance}.sock"
    start = time.monotonic()
    connect_by = start + connect_timeout
    while True:
        try:
            st = os.lstat(path)
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
                raise PermissionError(f"{path} is not this user's socket")
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(max(0.05, connect_by - time.monotonic()))
                sock.connect(os.fspath(path))
            except OSError:
                sock.close()
                raise
            break
        except FileNotFoundError, ConnectionRefusedError:
            # the owner may be between taking the lock and listening — or gone
            if not _lock_held(d / f"{instance}.lock"):
                raise NoServer("no editor owns the instance") from None
            if time.monotonic() >= connect_by:
                raise TimeoutError("the running editor does not accept connections") from None
            time.sleep(0.05)
    with sock:
        deadline = start + connect_timeout + reply_timeout
        sock.settimeout(max(0.05, deadline - time.monotonic()))
        sock.sendall(data)
        return _read_message(sock, max_bytes, deadline)


def _lock_held(lock: Path) -> bool:
    try:
        fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)  # also releases a lock we just took
    return False
