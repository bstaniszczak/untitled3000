"""platform.posixfs: network file system detection from the Linux / macOS mount table.

The parsers are pure, so they run on every OS; the live-table tests only where it exists.
"""

from __future__ import annotations

import ctypes
import os
import sys

import pytest

from untitled3000 import platform
from untitled3000.platform import posixfs

PROC_MOUNTS = """\
/dev/sdd / ext4 rw,relatime,discard,errors=remount-ro 0 0
tmpfs /tmp tmpfs rw,nosuid,nodev 0 0
C:\\134 /mnt/c 9p rw,noatime,dirsync,aname=drvfs;path=C:\\;uid=1000 0 0
server:/export /mnt/nfs nfs4 rw,relatime,vers=4.2 0 0
//nas/share /mnt/my\\040share cifs rw,relatime,vers=3.1.1 0 0
me@host:/home/me /home/me/remote fuse.sshfs rw,nosuid,nodev 0 0
/dev/sdb1 /media/usb vfat rw 0 0
portal /run/user/1000/doc fuse.portal rw 0 0
"""


def test_parse_proc_mounts_unescapes_mount_points() -> None:
    mounts = posixfs.parse_proc_mounts(PROC_MOUNTS)
    assert ("/", "ext4") in mounts
    assert ("/mnt/my share", "cifs") in mounts
    assert len(mounts) == 8


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/home/me/project/a.py", "local"),
        ("/tmp/x", "local"),
        ("/mnt/c/Users/me", "remote"),  # WSL drvfs: no inotify for Windows-side changes
        ("/mnt/c", "remote"),
        ("/mnt/cc/x", "local"),  # a prefix of the name is not the mount point
        ("/mnt/nfs/deep/file", "remote"),
        ("/mnt/my share/doc.txt", "remote"),
        ("/home/me/remote/src", "remote"),
        ("/media/usb/notes.md", "local"),
        ("/run/user/1000/doc/x", "local"),  # a local FUSE file system
    ],
)
def test_classify(path: str, expected: str) -> None:
    assert posixfs.classify(path, posixfs.parse_proc_mounts(PROC_MOUNTS)) == expected


def test_later_mount_on_same_point_wins() -> None:
    mounts = [("/", "ext4"), ("/data", "ext4"), ("/data", "nfs")]
    assert posixfs.classify("/data/x", mounts) == "remote"
    assert posixfs.classify("/x", []) is None


@pytest.mark.parametrize(
    ("fstype", "network"),
    [
        ("nfs", True),
        ("NFS4", True),
        ("smbfs", True),
        ("afpfs", True),
        ("webdav", True),
        ("macfuse", True),
        ("fuse.rclone", True),
        ("fuse.gvfsd-fuse", False),
        ("fuseblk", False),
        ("apfs", False),
        ("ext4", False),
        ("btrfs", False),
        ("overlay", False),
    ],
)
def test_is_network_fs(fstype: str, network: bool) -> None:
    assert posixfs.is_network_fs(fstype) is network


def test_mac_statfs_layout_and_decoding() -> None:
    assert ctypes.sizeof(posixfs.MacStatfs) == 2168
    a, b = posixfs.MacStatfs(), posixfs.MacStatfs()
    a.f_fstypename, a.f_mntonname = b"apfs", b"/"
    b.f_fstypename, b.f_mntonname = b"smbfs", b"/Volumes/Team Share"
    mounts = posixfs.mac_mounts_from([a, b])
    assert mounts == [("/", "apfs"), ("/Volumes/Team Share", "smbfs")]
    assert posixfs.classify("/Volumes/Team Share/x", mounts) == "remote"
    assert posixfs.classify("/Users/me", mounts) == "local"


def test_current_mounts_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake() -> list[posixfs.Mount]:
        calls.append(1)
        return [("/", "ext4")]

    monkeypatch.setattr(posixfs, "_cache", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(posixfs, "read_linux_mounts", fake)
    assert posixfs.mount_kind("/a") == "local"
    assert posixfs.mount_kind("/b") == "local"
    assert len(calls) == 1


@pytest.mark.skipif(platform.IS_WINDOWS, reason="needs a POSIX mount table")
def test_live_mount_table_has_a_root() -> None:
    assert posixfs.mount_for("/", posixfs.current_mounts()) is not None


def test_reveal_command() -> None:
    argv = platform.reveal_command("x")
    if platform.IS_WINDOWS:
        assert isinstance(argv, str)
        exe, _, rest = argv.partition(" /select,")
        assert os.path.isabs(exe.strip('"')) and exe.lower().strip('"').endswith("explorer.exe")
        assert rest == '"x"'
        # a comma in the path stays inside the quotes (Explorer splits at commas)
        comma = platform.reveal_command(r"C:\a,b\c d.txt")
        assert isinstance(comma, str) and comma.endswith(r' /select,"C:\a,b\c d.txt"')
    elif platform.IS_MACOS:
        assert argv == ["open", "-R", "x"]
    else:
        assert argv is None
