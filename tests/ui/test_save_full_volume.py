"""FILE.1: saving onto a full volume, end to end through the real ``save_view`` of an open tab
(the low-level write fails with ENOSPC): the error is shown, the file on disk keeps its bytes,
the tab stays dirty and a later save succeeds."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000.core import safe_write


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


@pytest.mark.parametrize("sync", [False, True])
def test_save_onto_a_full_volume(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync: bool
) -> None:
    folder = tmp_path / "work"
    folder.mkdir()
    p = folder / "big.txt"
    original = b"precious original\n" * 50
    p.write_bytes(original)
    view = _open(u3k, p)
    view.AddText("new text ")
    assert view.dirty

    real = safe_write._write_fd

    def full(fd: int, data: bytes) -> None:
        os.write(fd, data[:7])  # some of it fits, then the volume is full
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(safe_write, "_write_fd", full)
    ok = u3k.save_view(view, sync=sync)
    if sync:
        assert ok is False
    assert pump(lambda: "Cannot save" in u3k.status.GetStatusText(0))
    assert "No space left" in u3k.status.GetStatusText(0)
    assert p.read_bytes() == original
    assert view.dirty
    assert [f.name for f in folder.iterdir()] == ["big.txt"]  # no temp file left

    monkeypatch.setattr(safe_write, "_write_fd", real)  # space freed
    assert u3k.save_view(view, sync=sync)
    assert pump(lambda: not view.dirty)
    assert p.read_bytes().startswith(b"new text precious original")
    assert pump(lambda: "Saved big.txt" in u3k.status.GetStatusText(0))
