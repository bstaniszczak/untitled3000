"""Atomic file replacement shared by the editor's saves and the app's own state files.

* :func:`create_temp` makes a temp file next to the target with an unpredictable name,
  created exclusively (``O_CREAT | O_EXCL``: never an existing file or a planted symlink).
  Its mode is ``0o666`` minus the umask, like any new file (``private=True``: ``0o600``).
* :func:`atomic_write` writes the temp file, fsyncs it and ``os.replace``-s it over the
  target, so readers see either the old or the new file, never a torn one. The temp file is
  removed on every failure path. A symlinked target is followed (the link stays a link) and
  an existing target's permission bits are kept, when asked to (user files).
* :func:`in_place_fallback_ok` tells which failures of an atomic write may be retried as a
  plain in-place write: only permission / sharing errors, which happen before anything was
  written to the target. A failed data write (disk full, I/O error, quota) is never retried
  in place — that would truncate the original first and then fail the same way.

Temp names are ``.<name>.<random hex>.u3k-tmp`` (:data:`TMP_SUFFIX`; plugins' file watches
and :func:`~untitled3000.core.jsonstore.remove_stale_temp_files` recognise them).

All functions block: run them off the GUI thread.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat as stat_mod
import time
from pathlib import Path

TMP_SUFFIX = ".u3k-tmp"
_TEMP_ATTEMPTS = 100
_REPLACE_RETRIES = 5
_REPLACE_DELAY = 0.02

# errors of the *atomic* path that an in-place write may still get past: no right to create
# a file in the folder / to replace the target, the target open without delete sharing
# (Windows: ERROR_ACCESS_DENIED 5, ERROR_SHARING_VIOLATION 32), or a cross-device replace
_IN_PLACE_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EXDEV})
_IN_PLACE_WINERRORS = frozenset({5, 32})


def temp_name(name: str) -> str:
    """A new unpredictable temp file name for a target called ``name``."""
    return f".{name}.{secrets.token_hex(8)}{TMP_SUFFIX}"


def create_temp(directory: Path, name: str, *, private: bool = False) -> tuple[int, Path]:
    """``(fd, path)`` of a new, exclusively created temp file in ``directory`` (binary,
    write-only, not inherited by child processes)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= (
        getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    mode = 0o600 if private else 0o666
    for _ in range(_TEMP_ATTEMPTS):
        tmp = directory / temp_name(name)
        try:
            return os.open(tmp, flags, mode), tmp
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no free temporary file name", str(directory))


def link_target(path: Path) -> Path:
    """``path``, or the file a symlink at ``path`` points to (relative links resolved)."""
    if path.is_symlink():
        return Path(os.path.realpath(path))
    return path


def _write_fd(fd: int, data: bytes) -> None:
    """Write all of ``data`` (a separate function: tests inject a failing write here)."""
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def replace_with_retry(src: Path, dst: Path) -> None:
    """``os.replace``; on Windows a ``PermissionError`` while another process (indexer,
    antivirus) holds ``dst`` open is retried briefly before giving up."""
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRIES - 1:
                raise
            time.sleep(_REPLACE_DELAY * (attempt + 1))


def atomic_write(
    path: Path,
    data: bytes,
    *,
    fsync: bool = True,
    private: bool = False,
    follow_links: bool = True,
    keep_mode: bool = True,
) -> Path:
    """Replace ``path`` with ``data`` atomically; returns the file actually written (the
    symlink's target when ``follow_links``). ``keep_mode``: an existing target's permission
    bits carry over; a new file gets the usual ``0o666`` minus umask (``private``: ``0o600``).
    Raises ``OSError``; the target is then unchanged and no temp file is left behind."""
    target = link_target(path) if follow_links else path
    fd, tmp = create_temp(target.parent, target.name, private=private)
    try:
        try:
            _write_fd(fd, data)
            if fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        if keep_mode:
            with contextlib.suppress(OSError):
                mode = stat_mod.S_IMODE(os.stat(target).st_mode)
                os.chmod(tmp, mode)
        replace_with_retry(tmp, target)
    except BaseException:
        discard(tmp)
        raise
    return target


def discard(tmp: Path) -> None:
    """Remove a temp file, also one made read-only (Windows refuses to delete those)."""
    try:
        tmp.unlink()
    except FileNotFoundError:
        return
    except OSError:
        with contextlib.suppress(OSError):
            os.chmod(tmp, stat_mod.S_IWRITE | stat_mod.S_IREAD)
            tmp.unlink()


def in_place_fallback_ok(exc: BaseException) -> bool:
    """Whether a failed :func:`atomic_write` may be retried as an in-place write: only
    permission / sharing errors (no folder write access, a locked or delete-protected
    target, a cross-device replace). Never after a data write failed (``ENOSPC``, ``EIO``,
    ``EDQUOT`` …): the in-place write would truncate the original first."""
    if not isinstance(exc, OSError):
        return False
    return getattr(exc, "winerror", None) in _IN_PLACE_WINERRORS or exc.errno in _IN_PLACE_ERRNOS


def write_in_place(path: Path, data: bytes, *, fsync: bool = True) -> None:
    """Overwrite ``path`` directly (truncates first: only the fallback for
    :func:`in_place_fallback_ok` errors)."""
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        if fsync:
            os.fsync(f.fileno())
