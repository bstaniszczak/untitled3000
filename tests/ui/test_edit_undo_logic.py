"""The undo of a multi-file edit without a window (ui/lsp/edit_undo.py): a fake frame, a fake
tab and the real files on disk; the async runner is replaced by an inline one so every
callback runs where the test can see it. Checks the all-or-nothing rule and that the
"running" flag is cleared on every way out."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from untitled3000.core import multi_edit_undo as U
from untitled3000.core import workspace_edit as W
from untitled3000.core.paths import path_key
from untitled3000.core.textfile import TextFormat
from untitled3000.ui.lsp import edit_undo as E

BEFORE = b"value = 2\n"
AFTER = b"total = 2\n"


class FakeView:
    def __init__(self, path: Path, counter: int = 3, text: str = "total = 1\n") -> None:
        self.buffer = SimpleNamespace(id=7, path=path, fmt=TextFormat())
        self.change_counter = counter
        self.text = text
        self.alive = True
        self.undone = 0

    def __bool__(self) -> bool:
        return self.alive

    def GetText(self) -> str:
        return self.text

    def GetLength(self) -> int:
        return len(self.text.encode())

    def CanUndo(self) -> bool:
        return True

    def Undo(self) -> None:
        self.undone += 1


class FakeFrame:
    def __init__(self, project: Path | None = None) -> None:
        self.project_root = project
        self.messages: list[str] = []
        self.errors: list[str] = []
        self.views: list[FakeView] = []
        self.edit_preview = SimpleNamespace(applied=None)
        self.app = SimpleNamespace(
            windows=[], runtime=None, dispatcher=None, settings=SimpleNamespace(get=lambda *a: "")
        )

    def all_views(self) -> list[FakeView]:
        return self.views

    def set_status_message(self, message: str, timeout: float = 4.0) -> None:
        self.messages.append(message)

    def show_error(self, message: str) -> None:
        self.errors.append(message)


def inline_run_async(
    runtime: Any, dispatcher: Any, coro: Any, *, on_done: Any, on_error: Any, **_: Any
) -> None:
    try:
        result = asyncio.run(coro)
    except Exception as exc:
        on_error(exc)
        return
    on_done(result)


def undo(frame: FakeFrame) -> None:
    E.undo_last(cast(Any, frame))


def tabs_changed(frame: FakeFrame, applied: E.AppliedEdit, states: dict[str, Any]) -> str | None:
    return E._tabs_changed(cast(Any, frame), applied, states)


@pytest.fixture(autouse=True)
def inline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(E, "run_async", inline_run_async)


def make(
    tmp_path: Path, *, tab: FakeView | None = None, project: Path | None = None
) -> tuple[FakeFrame, E.AppliedEdit, Path]:
    """A disk file written by the edit (and a tab, if given) as the applied edit."""
    disk = tmp_path / "b.py"
    disk.write_bytes(AFTER)
    key = path_key(disk)
    files = [U.disk_file(key, disk, BEFORE, AFTER)]
    views: dict[str, Any] = {}
    if tab is not None:
        tab_key = path_key(tab.buffer.path)
        files.insert(0, U.tab_file(tab_key, tab.buffer.path, 7, 3))
        import weakref

        views[tab_key] = weakref.ref(tab)
    frame = FakeFrame(project)
    if tab is not None:
        frame.views.append(tab)
    applied = E.AppliedEdit(
        U.MultiEditRecord("Rename", tuple(files)), views, {key: AFTER}, len(files), project
    )
    frame.edit_preview.applied = applied
    return frame, applied, disk


def test_undo_reverts_the_disk_file_and_clears_the_flag(tmp_path: Path) -> None:
    frame, applied, disk = make(tmp_path)
    undo(frame)
    assert disk.read_bytes() == BEFORE
    assert frame.edit_preview.applied is None and not applied.busy
    assert frame.messages[-1].startswith("Undid the edit")


def test_flag_cleared_after_changed_since_the_edit(tmp_path: Path) -> None:
    frame, applied, disk = make(tmp_path)
    disk.write_bytes(b"edited elsewhere\n")
    undo(frame)
    assert not applied.busy and frame.edit_preview.applied is applied
    assert "Not undone" in frame.messages[-1] and "b.py" in frame.messages[-1]
    assert disk.read_bytes() == b"edited elsewhere\n"
    undo(frame)  # can be tried again
    assert len(frame.messages) == 2


def test_flag_cleared_after_a_refused_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame, applied, disk = make(tmp_path)

    def refuse(edits: Any) -> None:
        raise W.EditRefused("b.py: changed on disk meanwhile — run it again")

    monkeypatch.setattr(E, "write_disk_edits", refuse)
    undo(frame)
    assert not applied.busy and "changed on disk meanwhile" in frame.messages[-1]
    assert disk.read_bytes() == AFTER


def test_flag_cleared_when_a_callback_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = FakeView(tmp_path / "a.py")
    frame, applied, _disk = make(tmp_path, tab=tab)

    def boom(*a: Any) -> None:
        raise RuntimeError("revert exploded")

    monkeypatch.setattr(E, "_revert_tabs", boom)
    undo(frame)
    assert not applied.busy  # the next Undo can run
    assert frame.errors and "revert exploded" in frame.errors[0]


def test_flag_cleared_after_put_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tab = FakeView(tmp_path / "a.py")
    frame, applied, disk = make(tmp_path, tab=tab)
    real = E.write_disk_edits

    def write_then_type(edits: Any) -> None:
        real(edits)
        tab.change_counter += 1  # the user typed while the disk was written back

    monkeypatch.setattr(E, "write_disk_edits", write_then_type)
    undo(frame)
    assert not applied.busy
    assert "Not undone" in frame.messages[-1] and "a.py changed meanwhile" in frame.messages[-1]
    assert disk.read_bytes() == AFTER  # put back: the edit is as it was
    assert tab.undone == 0


def test_put_back_names_a_file_someone_else_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = FakeView(tmp_path / "a.py")
    frame, applied, disk = make(tmp_path, tab=tab)
    real = E.write_disk_edits

    def write_type_and_overwrite(edits: Any) -> None:
        real(edits)
        tab.change_counter += 1
        disk.write_bytes(b"someone else\n")  # then another program writes the file

    monkeypatch.setattr(E, "write_disk_edits", write_type_and_overwrite)
    undo(frame)
    assert not applied.busy and disk.read_bytes() == b"someone else\n"
    assert "left as they are, changed by someone else since: b.py" in frame.messages[-1]
    assert "could not restore" not in frame.messages[-1]


def test_setup_failure_clears_the_flag_and_raises(tmp_path: Path) -> None:
    frame, applied, _ = make(tmp_path)

    def broken() -> list[FakeView]:
        raise RuntimeError("no views")

    frame.all_views = broken  # type: ignore[method-assign]
    frame.app.windows = []
    with pytest.raises(RuntimeError, match="no views"):
        undo(frame)
    assert not applied.busy


def test_a_second_call_while_busy_is_ignored_and_a_stale_flag_heals(tmp_path: Path) -> None:
    frame, applied, disk = make(tmp_path)
    applied.begin()
    undo(frame)
    assert disk.read_bytes() == AFTER and not frame.messages  # ignored
    applied.busy_since = time.monotonic() - E.BUSY_TIMEOUT_S - 1  # its future was cancelled
    assert not applied.busy
    undo(frame)
    assert disk.read_bytes() == BEFORE


def test_project_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # the window has left the edit's project: the record is dropped, nothing changes
    frame, applied, disk = make(tmp_path, project=tmp_path)
    frame.project_root = tmp_path / "other"
    undo(frame)
    assert frame.edit_preview.applied is None and disk.read_bytes() == AFTER
    assert frame.messages[-1] == "No multi-file edit to undo"
    # … or leaves it while the files are being read
    frame, applied, disk = make(tmp_path, project=tmp_path)

    def switch_then_run(runtime: Any, dispatcher: Any, coro: Any, **kw: Any) -> None:
        frame.project_root = tmp_path / "other"
        inline_run_async(runtime, dispatcher, coro, **kw)

    monkeypatch.setattr(E, "run_async", switch_then_run)
    undo(frame)
    assert disk.read_bytes() == AFTER and not applied.busy


def test_a_vanished_or_destroyed_tab_counts_as_changed(tmp_path: Path) -> None:
    tab = FakeView(tmp_path / "a.py")
    frame, applied, _ = make(tmp_path, tab=tab)
    assert tabs_changed(frame, applied, {}) is None  # type: ignore[arg-type]
    tab.alive = False  # destroyed
    assert tabs_changed(frame, applied, {}) == "a.py changed meanwhile"  # type: ignore[arg-type]
    tab.alive = True
    del frame.views[:]
    # the file written on disk was compared by a tab that is gone now
    (tmp_path / "x").mkdir()
    frame2, applied2, disk = make(tmp_path / "x")
    key = path_key(disk)
    states = {key: U.FileState(tab=(1, 1), tab_hash=b"h")}
    assert tabs_changed(frame2, applied2, states) == "b.py changed meanwhile"  # type: ignore[arg-type]
    assert tabs_changed(frame2, applied2, {}) is None  # type: ignore[arg-type]


def test_the_record_holds_its_tabs_weakly(tmp_path: Path) -> None:
    tab = FakeView(tmp_path / "a.py")
    _, applied, _ = make(tmp_path, tab=tab)
    key = path_key(tab.buffer.path)
    assert applied.view(key) is tab
    del tab
    import gc

    gc.collect()
    assert applied.view(key) is None
