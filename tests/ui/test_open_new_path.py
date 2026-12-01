"""A file that does not exist yet, given on the command line, opens as an empty tab."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump


def test_missing_file_opens_as_a_clean_empty_tab_and_save_creates_it(
    u3k: Any, tmp_path: Path
) -> None:
    path = tmp_path / "nowy.py"
    u3k.open_files([path], create_missing=True)
    assert pump(lambda: u3k.find_view(path) is not None)
    view = u3k.find_view(path)
    assert view.buffer.display_name == "nowy.py"
    assert view.buffer.syntax == "python"
    assert view.GetText() == "" and not view.dirty
    assert not path.exists()  # nothing is created before the first save
    pump(lambda: False, timeout=0.6)  # the watcher must not call it deleted
    assert not view.buffer.deleted_on_disk
    view.AddText("x = 1\n")
    assert u3k.save_view(view)  # no Save As dialog: the tab has its path
    assert pump(lambda: path.exists() and not view.dirty, timeout=5)
    assert path.read_text(encoding="utf-8") == "x = 1\n"
    pump(lambda: False, timeout=0.6)  # our own write is not an external change
    assert not view.dirty and not view.buffer.conflict


def test_missing_parent_folder_is_an_error(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(u3k, "show_error", errors.append)
    path = tmp_path / "no_such_dir" / "a.py"
    u3k.open_files([path], create_missing=True)
    assert pump(lambda: bool(errors))
    assert "File not found" in errors[0]
    assert u3k.find_view(path) is None


def test_without_the_flag_a_missing_file_is_still_an_error(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(u3k, "show_error", errors.append)
    path = tmp_path / "nowy.py"
    u3k.open_file(path)  # Goto Anything, the file tree, drops …
    assert pump(lambda: bool(errors))
    assert u3k.find_view(path) is None


def test_existing_file_is_unchanged(u3k: Any, tmp_path: Path) -> None:
    path = tmp_path / "a.py"
    path.write_bytes(b"a = 1\n")
    u3k.open_files([path], create_missing=True)
    assert pump(lambda: u3k.find_view(path) is not None)
    view = u3k.find_view(path)
    assert view.GetText() == "a = 1\n" and not view.dirty
    assert view.buffer.disk_mtime_ns is not None
