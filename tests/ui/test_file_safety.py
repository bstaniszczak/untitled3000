"""Loading, reloading and saving files without losing text (real MainFrame, isolated config;
the 0.6 file safety fixes)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from tests.ui.conftest import pump


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


# -- D-34: a same-size rewrite within one coarse mtime tick ---------------------------------
def test_same_size_rewrite_in_the_same_mtime_tick_reloads(u3k: Any, tmp_path: Path) -> None:
    """FAT/exFAT keep mtimes to 2 s: a rewrite keeping size and mtime is invisible to the
    watcher; the content hash taken at load finds it once the tick is over."""
    p = tmp_path / "fat.txt"
    p.write_bytes(b"x = 1\n")
    now = time.time_ns()
    os.utime(p, ns=(now, now))
    view = _open(u3k, p)
    assert view.buffer.disk_digest is not None
    new = tmp_path / "new.txt"
    new.write_bytes(b"x = 2\n")
    os.utime(new, ns=(now, now))
    os.replace(new, p)  # same size, same mtime: (mtime, size) cannot tell
    assert pump(lambda: view.GetText() == "x = 2\n", timeout=8)
    assert not view.dirty


def test_same_size_rewrite_of_a_dirty_buffer_shows_the_conflict(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "fat.txt"
    p.write_bytes(b"x = 1\n")
    now = time.time_ns()
    os.utime(p, ns=(now, now))
    view = _open(u3k, p)
    view.AddText("mine ")
    new = tmp_path / "new.txt"
    new.write_bytes(b"x = 2\n")
    os.utime(new, ns=(now, now))
    os.replace(new, p)
    assert pump(lambda: view.buffer.conflict, timeout=8)
    assert view.GetText() == "mine x = 1\n"
