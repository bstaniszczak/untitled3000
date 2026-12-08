"""``buffer_op.apply_buffer_edit`` with a fake window (no wx): the file is opened, checked
against the edit's base and replaced; a failed open settles with an honest message."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.ui.diffview import buffer_op
from untitled3000.ui.diffview.sources import BufferEdit


class FakeView:
    def __init__(self, text: str) -> None:
        self.text = text
        self.buffer = SimpleNamespace(preview_only=None)
        self.replaced: list[str] = []
        self.read_only = False

    def GetReadOnly(self) -> bool:
        return self.read_only

    def get_text(self) -> str:
        return self.text

    def replace_all_text(self, new: str) -> bool:
        self.replaced.append(new)
        self.text = new
        return True


class FakeFrame:
    """``open`` decides what ``open_file`` does: a view's text opens it, None fails."""

    def __init__(self, open_with: str | None, opened: bool = False) -> None:
        self.app = SimpleNamespace(dispatcher=ManualDispatcher())
        self.open_with = open_with
        self.view = FakeView(open_with) if opened and open_with is not None else None
        self.opens = 0

    def __bool__(self) -> bool:
        return True

    def open_file(self, path: Path, *, then: Any, **kw: Any) -> None:
        self.opens += 1
        if self.view is None and self.open_with is not None:
            self.view = FakeView(self.open_with)
        if self.view is not None:
            then(self.view)


def run(frame: FakeFrame, edit: BufferEdit) -> list[Any]:
    out: list[Any] = []
    buffer_op.apply_buffer_edit(frame, edit, lambda: out.append("done"), out.append)  # type: ignore[arg-type]
    frame.app.dispatcher.advance(buffer_op.OPEN_TIMEOUT + 1)  # virtual time
    return out


def test_a_failed_open_settles_with_a_could_not_open_message() -> None:
    out = run(FakeFrame(None), BufferEdit(Path("x/gone.py"), "t", "b", "m"))
    assert len(out) == 1 and isinstance(out[0], Exception)
    assert str(out[0]) == "Could not open gone.py"


def test_the_edit_replaces_the_buffer_when_the_base_matches() -> None:
    frame = FakeFrame("a\r\nb\r\n", opened=True)
    out = run(frame, BufferEdit(Path("f.py"), "a\nB\n", "a\nb\n", "m"))
    assert out == ["done"]
    assert frame.view is not None and frame.view.text == "a\r\nB\r\n"  # the buffer's endings


def test_a_state_only_edit_neither_opens_nor_checks() -> None:
    frame = FakeFrame("typed\n")  # not open; its text differs from the base
    out = run(frame, BufferEdit(Path("f.py"), None, "other\n", "accepted"))
    assert out == ["done"] and frame.opens == 0 and frame.view is None


def test_a_changed_buffer_is_refused() -> None:
    frame = FakeFrame("typed\n", opened=True)
    out = run(frame, BufferEdit(Path("f.py"), "x\n", "old\n", "m"))
    assert len(out) == 1 and str(out[0]) == buffer_op.CHANGED
    assert frame.view is not None and frame.view.replaced == []


def test_a_read_only_buffer_is_refused() -> None:
    frame = FakeFrame("a\nb\n", opened=True)
    assert frame.view is not None
    frame.view.read_only = True
    out = run(frame, BufferEdit(Path("f.py"), "a\nB\n", "a\nb\n", "m"))
    assert len(out) == 1 and "read-only" in str(out[0]) and frame.view.replaced == []
