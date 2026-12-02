"""Results that arrive after a tab moved as a new view (ui/editor/move.py) reach the new view,
never the retired one: a save, a reload. GUI tests (they run on CI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump
from untitled3000.ui.editor.move import move_view


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def test_a_save_finishing_after_a_move_marks_the_new_view_saved(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(b"one\n")  # bytes: write_text writes CRLF on Windows
    old = _open(u3k, p)
    old.AddText("zero\n")
    assert u3k.save_view(old)  # async write: finishes a few dispatcher turns later
    new = move_view(old, u3k.notebook)
    assert pump(lambda: not new.dirty)
    st = p.stat()
    assert new.buffer.disk_mtime_ns == st.st_mtime_ns and new.buffer.disk_size == st.st_size
    assert p.read_bytes() == b"zero\none\n"
    assert not new.buffer.conflict
    if old:  # the retired view's own empty document was never touched
        assert old.GetText() == ""


def test_a_reload_finishing_after_a_move_lands_in_the_new_view(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "r.txt"
    p.write_bytes(b"before\n")  # bytes: write_text writes CRLF on Windows
    old = _open(u3k, p)
    p.write_bytes(b"after\n")
    u3k.reload_view(old, confirm=False)
    new = move_view(old, u3k.notebook)
    assert pump(lambda: new.GetText() == "after\n")
    assert not new.dirty
