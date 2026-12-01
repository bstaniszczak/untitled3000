"""The stat of a loaded file never describes newer bytes than the ones read, and a snapshot
too fresh to trust carries a content hash (D-34: external changes could be missed)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import textfile
from untitled3000.core.reload import ReloadAction, decide, file_hash
from untitled3000.core.textfile import content_hash, read_text_file, read_text_file_as
from untitled3000.core.watch import Changed

OLD_NS = 1_600_000_000 * 10**9  # 2020: long before any coarse mtime tick


class _WriteDuringRead:
    """A file handle whose ``read()`` lets another program rewrite the file right after the
    bytes were read (the race between reading and taking the stat)."""

    def __init__(self, path: Path) -> None:
        self._f = open(path, "rb")  # noqa: SIM115 - closed in __exit__
        self._path = path

    def __enter__(self) -> _WriteDuringRead:
        return self

    def __exit__(self, *exc: object) -> None:
        self._f.close()

    def fileno(self) -> int:
        return self._f.fileno()

    def seek(self, pos: int) -> int:
        return self._f.seek(pos)

    def read(self, n: int = -1) -> bytes:
        if n >= 0:  # the binary probe of the first bytes
            return self._f.read(n)
        data = self._f.read()
        self._path.write_bytes(b"rewritten by another program\n")
        os.utime(self._path, ns=(OLD_NS + 10**9, OLD_NS + 10**9))
        return data


@pytest.mark.parametrize("reader", [read_text_file, lambda p: read_text_file_as(p, "utf-8")])
def test_stat_is_taken_before_the_bytes_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: Any
) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(b"original\n")
    os.utime(p, ns=(OLD_NS, OLD_NS))
    monkeypatch.setattr(textfile, "open", lambda path, _mode: _WriteDuringRead(path), raising=False)
    loaded = reader(p)
    assert loaded.text == "original\n"
    # the recorded state is the one the bytes came from, so the later write still differs
    assert (loaded.mtime_ns, loaded.size) == (OLD_NS, len(b"original\n"))
    st = p.stat()
    change = Changed(p, st.st_mtime_ns, st.st_size)
    assert decide(False, loaded.mtime_ns, loaded.size, change) is ReloadAction.RELOAD


def test_fresh_snapshot_carries_a_digest_old_one_does_not(tmp_path: Path) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(b"x = 1\n")
    now = time.time_ns()
    os.utime(p, ns=(now, now))
    fresh = read_text_file(p)
    assert fresh.digest == content_hash(b"x = 1\n") == file_hash(p)
    os.utime(p, ns=(OLD_NS, OLD_NS))
    assert read_text_file(p).digest is None
    assert read_text_file_as(p, "utf-8").digest is None


def test_same_size_rewrite_in_the_same_tick_is_found_by_the_digest(tmp_path: Path) -> None:
    """FAT/exFAT: the rewrite keeps mtime and size; only the content hash tells."""
    p = tmp_path / "a.txt"
    p.write_bytes(b"x = 1\n")
    now = time.time_ns()
    os.utime(p, ns=(now, now))
    loaded = read_text_file(p)
    p.write_bytes(b"x = 2\n")
    os.utime(p, ns=(now, now))
    same = Changed(p, loaded.mtime_ns, loaded.size)
    assert decide(False, loaded.mtime_ns, loaded.size, same) is ReloadAction.NONE
    assert loaded.digest is not None
    action = decide(
        False, loaded.mtime_ns, loaded.size, same, known_hash=loaded.digest, disk_hash=file_hash(p)
    )
    assert action is ReloadAction.RELOAD
