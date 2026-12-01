r"""Network file system detection on Linux and macOS (the POSIX side of ``drive_type``).

Decides whether native change notifications (inotify / FSEvents through watchdog) can be
trusted for a path: they cannot on network file systems (NFS, SMB/CIFS, sshfs, …) and not on
WSL's ``/mnt/c`` either (``9p`` / ``drvfs``: changes made from Windows produce no inotify
events). Those paths are watched by polling (ARCHITECTURE §9a).

Never touches the file system behind the path — a dead NFS server must not hang the GUI
thread:

* **Linux**: the mount table ``/proc/self/mounts`` (procfs, answered by the kernel without
  asking the mounted file systems); the longest mount point containing the path wins.
* **macOS**: ``getmntinfo(MNT_NOWAIT)`` — the kernel's cached ``statfs`` of every mount
  (``f_fstypename`` + ``f_mntonname``), again without contacting the servers.

The table is cached for :data:`CACHE_SECONDS` (mounts change rarely; a new mount is picked up
on the next lookup after that). Parsing is pure and tested on every OS.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import posixpath
import sys
import threading
import time
from collections.abc import Iterable, Sequence
from typing import Literal

type MountKind = Literal["local", "remote"]
type Mount = tuple[str, str]  # (mount point, file system type)

CACHE_SECONDS = 5.0

#: File system types whose change notifications cannot be trusted (or do not exist).
NETWORK_FS_TYPES = frozenset(
    {
        # Linux
        "nfs",
        "nfs4",
        "cifs",
        "smb3",
        "smbfs",
        "ncpfs",
        "afs",
        "coda",
        "ceph",
        "glusterfs",
        "lustre",
        "gpfs",
        "ocfs2",
        "9p",  # WSL2 drvfs (/mnt/c) and virtio shares: no inotify for host-side changes
        "drvfs",  # WSL1
        "v9fs",
        "virtiofs",
        "davfs",
        # macOS
        "afpfs",
        "webdav",
        "ftp",
        "nfs3",
    }
)

#: FUSE file systems backed by a network (``fuse.<name>`` on Linux; macFUSE reports the
#: generic ``macfuse`` / ``osxfuse`` type, treated as network since local FUSE is rare).
NETWORK_FUSE = frozenset(
    {
        "sshfs",
        "rclone",
        "s3fs",
        "gcsfuse",
        "davfs",
        "davfs2",
        "curlftpfs",
        "smbnetfs",
        "goofys",
        "juicefs",
        "glusterfs",
        "cephfs",
    }
)
MAC_FUSE_TYPES = frozenset({"macfuse", "osxfuse", "osxfusefs", "fusefs"})


def is_network_fs(fstype: str) -> bool:
    """True for a file system type (``/proc/mounts`` column 3, ``f_fstypename``) on which
    change notifications cannot be trusted."""
    t = fstype.lower()
    if t in NETWORK_FS_TYPES or t in MAC_FUSE_TYPES:
        return True
    if t.startswith("fuse."):
        return t[5:] in NETWORK_FUSE
    if t.startswith("fuseblk") or t == "fuse":
        return False
    return t.startswith("nfs") or t.startswith("smb")


def _unescape(field: str) -> str:
    r"""``/proc/mounts`` escapes space, tab, newline and backslash as ``\040`` etc."""
    if "\\" not in field:
        return field
    out: list[str] = []
    i = 0
    while i < len(field):
        c = field[i]
        code = field[i + 1 : i + 4]
        if c == "\\" and len(code) == 3 and all(d in "01234567" for d in code):
            out.append(chr(int(code, 8)))
            i += 4
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_proc_mounts(text: str) -> list[Mount]:
    """``(mount point, fs type)`` of every line of ``/proc/mounts`` (fstab format)."""
    mounts: list[Mount] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            mounts.append((_unescape(parts[1]), parts[2]))
    return mounts


def mount_for(path: str, mounts: Iterable[Mount]) -> Mount | None:
    """The mount containing absolute ``path``: the longest matching mount point (the last
    one listed wins among equal mount points — a later mount hides an earlier one)."""
    p = posixpath.normpath(path)
    best: Mount | None = None
    best_len = -1
    for point, fstype in mounts:
        mp = posixpath.normpath(point) if point else "/"
        match = True if mp == "/" else p == mp or p.startswith(mp + "/")
        if match and len(mp) >= best_len:
            best, best_len = (mp, fstype), len(mp)
    return best


def classify(path: str, mounts: Sequence[Mount]) -> MountKind | None:
    """``remote`` / ``local`` for ``path`` given a mount table; ``None`` if no mount matches."""
    m = mount_for(path, mounts)
    if m is None:
        return None
    return "remote" if is_network_fs(m[1]) else "local"


# --- reading the live table --------------------------------------------------------------------


def read_linux_mounts() -> list[Mount]:
    for name in ("/proc/self/mounts", "/proc/mounts"):
        try:
            with open(name, encoding="utf-8", errors="surrogateescape") as f:
                return parse_proc_mounts(f.read())
        except OSError:
            continue
    return []


MFSTYPENAMELEN = 16
MAXPATHLEN = 1024
MNT_NOWAIT = 2


class MacStatfs(ctypes.Structure):
    """``struct statfs`` of macOS with 64-bit inodes (the only layout on arm64, the
    ``$INODE64`` variant on x86_64). 2168 bytes."""

    _fields_ = [
        ("f_bsize", ctypes.c_uint32),
        ("f_iosize", ctypes.c_int32),
        ("f_blocks", ctypes.c_uint64),
        ("f_bfree", ctypes.c_uint64),
        ("f_bavail", ctypes.c_uint64),
        ("f_files", ctypes.c_uint64),
        ("f_ffree", ctypes.c_uint64),
        ("f_fsid", ctypes.c_int32 * 2),
        ("f_owner", ctypes.c_uint32),
        ("f_type", ctypes.c_uint32),
        ("f_flags", ctypes.c_uint32),
        ("f_fssubtype", ctypes.c_uint32),
        ("f_fstypename", ctypes.c_char * MFSTYPENAMELEN),
        ("f_mntonname", ctypes.c_char * MAXPATHLEN),
        ("f_mntfromname", ctypes.c_char * MAXPATHLEN),
        ("f_flags_ext", ctypes.c_uint32),
        ("f_reserved", ctypes.c_uint32 * 7),
    ]


def mac_mounts_from(entries: Sequence[MacStatfs]) -> list[Mount]:
    """``(mount point, fs type)`` of ``statfs`` records (decoded as the file system does)."""
    return [
        (
            os.fsdecode(e.f_mntonname),
            e.f_fstypename.decode("ascii", "replace"),
        )
        for e in entries
    ]


#: getmntinfo() returns a buffer libc keeps and reuses for every call, from any thread: a
#: second call (another worker asking at the same time) overwrites it while the first is
#: still reading. Calls and the copy out of the buffer are serialised.
_GETMNTINFO_LOCK = threading.Lock()


def read_mac_mounts() -> list[Mount]:
    libc_name = ctypes.util.find_library("c") or "libc.dylib"
    try:
        libc = ctypes.CDLL(libc_name, use_errno=True)
        # x86_64 keeps the old 32-bit-inode symbol as plain "getmntinfo"
        fn = getattr(libc, "getmntinfo$INODE64", None) or libc.getmntinfo
    except OSError, AttributeError:
        return []
    fn.argtypes = [ctypes.POINTER(ctypes.POINTER(MacStatfs)), ctypes.c_int]
    fn.restype = ctypes.c_int
    buf = ctypes.POINTER(MacStatfs)()
    with _GETMNTINFO_LOCK:
        n = fn(ctypes.byref(buf), MNT_NOWAIT)  # the buffer belongs to libc (reused, never freed)
        if n <= 0 or not buf:
            return []
        return mac_mounts_from([buf[i] for i in range(n)])  # copied out before unlocking


_cache: tuple[float, list[Mount]] | None = None


def current_mounts() -> list[Mount]:
    """This machine's mount table (Linux / macOS), cached for :data:`CACHE_SECONDS`."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < CACHE_SECONDS:
        return _cache[1]
    if sys.platform.startswith("linux"):
        mounts = read_linux_mounts()
    elif sys.platform == "darwin":
        mounts = read_mac_mounts()
    else:
        mounts = []
    _cache = (now, mounts)
    return mounts


def mount_kind(path: str) -> MountKind | None:
    """``remote`` / ``local`` for ``path`` on this machine; ``None`` when unknown."""
    try:
        mounts = current_mounts()
    except OSError, ValueError:
        return None
    return classify(os.path.abspath(path), mounts) if mounts else None
