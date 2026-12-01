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
    """main_frame._write_payload recording each text; the first write waits for the gate."""
    from untitled3000.ui import main_frame

    started: list[str] = []
    gate = threading.Event()
    real = main_frame._write_payload

    def slow(target: Path, payload: str | bytes, fmt: Any, **kwargs: Any) -> Any:
        started.append(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
        if len(started) == 1:
            gate.wait(10)
        return real(target, payload, fmt, **kwargs)

    monkeypatch.setattr(main_frame, "_write_payload", slow)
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


# -- D-22: Save As onto a file open in another tab -------------------------------------------
def _answer_save_as(monkeypatch: pytest.MonkeyPatch, path: Path, replace: bool) -> list[str]:
    from untitled3000.ui import dialogs

    asked: list[str] = []
    monkeypatch.setattr(dialogs, "ask_save_path", lambda *_a: path)

    def confirm(_parent: Any, message: str, *, action: str) -> bool:
        asked.append(message)
        return replace

    monkeypatch.setattr(dialogs, "confirm", confirm)
    return asked


def test_save_as_onto_an_open_file_replaces_its_tab(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = tmp_path / "a.txt"
    a.write_bytes(b"old a\n")
    old = _open(u3k, a)
    old.AddText("unsaved ")
    new = u3k.new_file()
    new.AddText("new text\n")
    asked = _answer_save_as(monkeypatch, a, replace=True)
    assert u3k.save_view(new, save_as=True)
    assert pump(lambda: old not in u3k.views() and not new.dirty, timeout=5)
    assert len(asked) == 1 and "already open in another tab" in asked[0]
    assert "discarding its unsaved changes" in asked[0]
    assert [v for v in u3k.views() if v.buffer.path == a] == [new]
    assert a.read_bytes() == b"new text\n"


def test_save_as_onto_an_open_file_can_be_cancelled(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = tmp_path / "a.txt"
    a.write_bytes(b"old a\n")
    old = _open(u3k, a)
    new = u3k.new_file()
    new.AddText("new text\n")
    _answer_save_as(monkeypatch, a, replace=False)
    assert not u3k.save_view(new, save_as=True)
    pump(lambda: False, timeout=0.3)
    assert old in u3k.views() and new.buffer.path is None
    assert a.read_bytes() == b"old a\n"


# -- D-24: a second open of a file that is still loading -------------------------------------
def test_enter_in_goto_anything_while_the_preview_loads(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import main_frame

    p = tmp_path / "big.py"
    p.write_bytes(b"line 0\nline 1\nline 2\n")
    reading, gate = threading.Event(), threading.Event()
    real = main_frame.read_text_file

    def slow(*args: Any, **kwargs: Any) -> Any:
        reading.set()
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(main_frame, "read_text_file", slow)
    u3k.open_preview(p)  # the preview tab starts loading
    assert pump(reading.is_set)
    landed: list[Any] = []
    u3k.commit_preview(p, then=lambda v: (v.GotoLine(2), landed.append(v)))  # Enter: line 3
    gate.set()
    assert pump(lambda: bool(landed), timeout=5)
    view = landed[0]
    assert not view.is_preview and u3k._preview_view is None  # a normal tab
    assert view.GetCurrentLine() == 2
    assert [v for v in u3k.views() if v.buffer.path == p] == [view]


# -- W-13: previews that are stale or too large ------------------------------------------------
def test_a_preview_read_that_finishes_after_moving_on_opens_no_tab(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import main_frame

    slow_p, fast_p = tmp_path / "slow.py", tmp_path / "fast.py"
    slow_p.write_bytes(b"slow\n")
    fast_p.write_bytes(b"fast\n")
    reading, gate = threading.Event(), threading.Event()
    real = main_frame.read_text_file

    def slow(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == slow_p:
            reading.set()
            gate.wait(10)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(main_frame, "read_text_file", slow)
    u3k.open_preview(slow_p)
    assert pump(reading.is_set)
    u3k.open_preview(fast_p)  # the highlight moved on
    assert pump(lambda: u3k.find_view(fast_p) is not None)
    gate.set()
    assert pump(lambda: not u3k._loading._by_key)
    assert u3k.find_view(slow_p) is None
    fast = u3k.find_view(fast_p)
    assert fast.is_preview and u3k._preview_view is fast
    u3k.close_preview()
    assert u3k.find_view(fast_p) is None


def test_a_file_above_the_large_file_threshold_is_not_previewed(u3k: Any, tmp_path: Path) -> None:
    from untitled3000.core.settings import parse_settings_object

    u3k.app.settings.set_layer(
        "user", parse_settings_object({"files": {"large_file_threshold_mb": 0.001}})
    )
    p = tmp_path / "big.txt"
    p.write_bytes(b"x" * 5000 + b"\n")
    u3k.open_preview(p)
    assert pump(lambda: "too large to preview" in u3k.status.GetStatusText(0))
    assert u3k.find_view(p) is None
    landed: list[Any] = []
    u3k.commit_preview(p, then=landed.append)  # Enter opens it in full
    assert pump(lambda: bool(landed))
    assert landed[0].GetLength() == 5001 and not landed[0].is_preview


def test_committing_a_preview_refused_as_too_large_reads_it_in_full(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.core.settings import parse_settings_object
    from untitled3000.ui import main_frame

    u3k.app.settings.set_layer(
        "user", parse_settings_object({"files": {"large_file_threshold_mb": 0.001}})
    )
    p = tmp_path / "big.txt"
    p.write_bytes(b"y" * 5000 + b"\n")
    reading, gate = threading.Event(), threading.Event()
    real = main_frame.read_text_file

    def slow(*args: Any, **kwargs: Any) -> Any:
        reading.set()
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(main_frame, "read_text_file", slow)
    u3k.open_preview(p)
    assert pump(reading.is_set)
    landed: list[Any] = []
    u3k.commit_preview(p, then=landed.append)  # Enter while the refused read runs
    gate.set()
    assert pump(lambda: bool(landed))
    assert landed[0].GetLength() == 5001 and not landed[0].is_preview


# -- D-3: a file loaded with replaced bytes is never saved silently --------------------------
def test_saving_a_lossy_buffer_asks_first(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.core.settings import parse_settings_object
    from untitled3000.ui import dialogs

    u3k.app.settings.set_layer(
        "user", parse_settings_object({"files": {"fallback_encoding": "utf-8"}})
    )
    data = "zażółć = café\n".encode("cp1250")
    p = tmp_path / "pl.txt"
    p.write_bytes(data)
    view = _open(u3k, p)
    assert view.buffer.lossy and view.buffer.suggested_encodings[0] == "cp1250"
    assert "(decoding errors)" in u3k.notebook.GetPageText(u3k.page_index(view))
    answers = ["cancel"]
    asked: list[tuple[str, str]] = []

    def ask(_parent: Any, name: str, encoding: str, suggestion: str) -> str:
        asked.append((encoding, suggestion))
        return answers.pop(0)

    monkeypatch.setattr(dialogs, "ask_save_lossy", ask)
    view.AddText("x")
    assert not u3k.save_view(view)
    assert asked == [("UTF-8", "Windows-1250 (Central European)")]
    assert p.read_bytes() == data  # nothing written
    answers.append("save")
    assert u3k.save_view(view)  # Save Anyway: written with U+FFFD, on purpose
    assert pump(lambda: not view.dirty)
    assert not view.buffer.lossy
    assert "(decoding errors)" not in u3k.notebook.GetPageText(u3k.page_index(view))
    assert "�".encode() in p.read_bytes()


# -- W-31: open and save UTF-8 without the str round trip: the bytes must survive ------------
_ROUND_TRIP = {
    "bom.txt": b"\xef\xbb\xbfbom line\nsecond\n",
    "polish.txt": "zażółć gęślą jaźń\nżółw\n".encode(),
    "crlf.txt": b"one\r\ntwo\r\nthree\r\n",
}


@pytest.mark.parametrize("name", sorted(_ROUND_TRIP))
def test_utf8_files_round_trip_byte_for_byte(u3k: Any, tmp_path: Path, name: str) -> None:
    original = _ROUND_TRIP[name]
    p = tmp_path / name
    p.write_bytes(original)
    view = _open(u3k, p)
    assert not view.dirty
    # a buffer edited and edited back: saving it leaves the content as it was
    view.InsertText(0, "X")
    view.DeleteRange(0, 1)
    assert view.dirty
    assert u3k.save_view(view, sync=True)
    assert p.read_bytes() == original
    # an edit changes only the edit: BOM, other characters and line endings stay
    view.InsertText(0, "X")
    assert u3k.save_view(view, sync=True)
    prefix = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
    assert p.read_bytes() == prefix + b"X" + original[len(prefix) :]
