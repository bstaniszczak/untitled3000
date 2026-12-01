"""Loading, reloading and saving files without losing text (real MainFrame, isolated config;
the 0.6 file safety fixes)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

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


# -- D-4: text typed while a silent reload reads the file -----------------------------------
def test_typing_during_a_silent_reload_goes_to_the_conflict_bar(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import main_frame

    p = tmp_path / "pulled.py"
    p.write_bytes(b"disk v1\n")
    view = _open(u3k, p)
    reading, gate = threading.Event(), threading.Event()
    real = main_frame.read_text_file_as

    def slow(*args: Any, **kwargs: Any) -> Any:  # a big file on a slow share
        reading.set()
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(main_frame, "read_text_file_as", slow)
    p.write_bytes(b"disk v2 from git pull\n")
    assert pump(reading.is_set, timeout=8)  # the watcher's silent reload is reading
    view.AddText("typed ")
    gate.set()
    assert pump(lambda: view.buffer.conflict, timeout=5)
    assert view.GetText() == "typed disk v1\n"  # never replaced
    assert view.page.conflict_bar.IsShown()
    view.page.conflict_bar.on_reload()  # the user decides
    assert pump(lambda: view.GetText() == "disk v2 from git pull\n")


# -- D-19: overlapping saves of one tab ------------------------------------------------------
def _gated_writes(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], threading.Event]:
    """main_frame.write_text_file recording each text; the first write waits for the gate."""
    from untitled3000.ui import main_frame

    started: list[str] = []
    gate = threading.Event()
    real = main_frame.write_text_file

    def slow(path: Path, text: str, fmt: Any, **kwargs: Any) -> Any:
        started.append(text)
        if len(started) == 1:
            gate.wait(10)
        return real(path, text, fmt, **kwargs)

    monkeypatch.setattr(main_frame, "write_text_file", slow)
    return started, gate


def test_overlapping_saves_of_one_tab_write_in_order(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "s.txt"
    p.write_bytes(b"v0\n")
    view = _open(u3k, p)
    started, gate = _gated_writes(monkeypatch)
    view.SetText("v1\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(started) == 1)
    view.SetText("v2\n")
    assert u3k.save_view(view)
    pump(lambda: False, timeout=0.3)
    assert started == ["v1\n"]  # the second save waits for the first one
    gate.set()
    assert pump(lambda: started == ["v1\n", "v2\n"] and not view.dirty, timeout=5)
    assert p.read_bytes() == b"v2\n"
    pump(lambda: False, timeout=0.6)  # the watcher must not see our own writes as a change
    assert not view.buffer.conflict and view.GetText() == "v2\n"


def test_closing_save_waits_for_a_background_save(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "s.txt"
    p.write_bytes(b"v0\n")
    view = _open(u3k, p)
    started, gate = _gated_writes(monkeypatch)
    view.SetText("v1\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(started) == 1)
    view.SetText("v2\n")
    threading.Timer(0.3, gate.set).start()
    assert u3k.save_view(view, sync=True)  # as when closing: waits, then writes the newest
    assert started == ["v1\n", "v2\n"]
    assert p.read_bytes() == b"v2\n"
    pump(lambda: False, timeout=0.6)  # the older write's result arrives: not applied
    assert not view.dirty and not view.buffer.conflict
