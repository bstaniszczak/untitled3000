"""The Edit Preview pane (ui/lsp/edit_preview.py + ui/lsp/edits.py): an edit of several files
waits for Apply / Cancel, stale text changes nothing, one preview at a time, a server edit is
always answered. The state machine itself is tested without a window in
tests/core/test_edit_preview_session.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump
from untitled3000.core.uris import path_to_uri


def _open(frame: Any, path: Path, text: str) -> Any:
    path.write_bytes(text.encode("utf-8"))
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def _edit(*files: tuple[Path, int, int, str]) -> dict[str, Any]:
    changes: dict[str, list[Any]] = {}
    for path, a, b, text in files:
        rng = {"start": {"line": 0, "character": a}, "end": {"line": 0, "character": b}}
        changes.setdefault(path_to_uri(path), []).append({"range": rng, "newText": text})
    return {"changes": changes}


def _start(frame: Any, edit: dict[str, Any], root: Path, **kw: Any) -> list[tuple[Any, ...]]:
    results: list[tuple[Any, ...]] = []
    frame.lsp.features.apply_workspace_edit(
        edit, root=root, on_done=lambda *r: results.append(r), **kw
    )
    return results


def _pending(frame: Any) -> Any:
    pane = frame.edit_preview
    assert pump(lambda: pane.pending, timeout=5.0)
    return pane


def test_two_files_open_the_pane_and_apply_changes_both(u3k: Any, tmp_path: Path) -> None:
    a = _open(u3k, tmp_path / "a.py", "value = 1\n")
    closed = tmp_path / "b.py"
    closed.write_bytes(b"value = 2\r\n")
    results = _start(
        u3k,
        _edit((tmp_path / "a.py", 0, 5, "total"), (closed, 0, 5, "total")),
        tmp_path,
        title="Rename value → total",
    )
    pane = _pending(u3k)
    assert u3k.panes.is_shown("edit_preview")
    state = pane.session.state_wire()
    assert state["title"] == "Rename value → total"
    assert state["summary"] == "2 files, 2 changes"
    assert not results and a.GetText() == "value = 1\n"  # nothing yet
    assert u3k.run_command("edit_preview.apply")
    assert pump(lambda: bool(results), timeout=5.0)
    assert results[0][0] is True and results[0][2] == 2
    assert a.GetText() == "total = 1\n" and closed.read_bytes() == b"total = 2\r\n"
    assert not pane.pending and not u3k.panes.is_shown("edit_preview")


def test_one_file_applies_at_once(u3k: Any, tmp_path: Path) -> None:
    a = _open(u3k, tmp_path / "a.py", "value = 1\n")
    results = _start(u3k, _edit((tmp_path / "a.py", 0, 5, "total")), tmp_path)
    assert pump(lambda: bool(results), timeout=5.0)
    assert results[0][0] is True and a.GetText() == "total = 1\n"
    assert not u3k.edit_preview.pending


def test_an_unchecked_file_is_not_changed(u3k: Any, tmp_path: Path) -> None:
    a = _open(u3k, tmp_path / "a.py", "value = 1\n")
    b = _open(u3k, tmp_path / "b.py", "value = 2\n")
    results = _start(
        u3k, _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total")), tmp_path
    )
    pane = _pending(u3k)
    key = pane.session.previews[1].key
    pane._on_command({"type": "toggle", "key": key, "checked": False})
    assert "partial" in pane.session.state_wire()["warning"]
    pane.apply()
    assert pump(lambda: bool(results), timeout=5.0)
    assert results[0][0] is True and results[0][2] == 1
    assert a.GetText() == "total = 1\n" and b.GetText() == "value = 2\n"


def test_text_typed_since_the_preview_changes_nothing(u3k: Any, tmp_path: Path) -> None:
    a = _open(u3k, tmp_path / "a.py", "value = 1\n")
    b = _open(u3k, tmp_path / "b.py", "value = 2\n")
    results = _start(
        u3k, _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total")), tmp_path
    )
    pane = _pending(u3k)
    b.AddText("# typed ")  # the preview was built from other text
    pane.apply()
    assert pane.pending and not results
    wire = pane.session.state_wire()
    assert "b.py" in wire["stale"] and wire["canApply"] is False and wire["canRefresh"]
    assert a.GetText() == "value = 1\n" and b.GetText() == "# typed value = 2\n"
    pane.cancel()  # a server edit / no rerun: answered "not applied"
    assert pump(lambda: bool(results), timeout=5.0)
    assert results[0][0] is False


def test_a_closed_file_changed_on_disk_since_the_preview_is_stale(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, tmp_path / "a.py", "value = 1\n")
    closed = tmp_path / "b.py"
    closed.write_bytes(b"value = 2\n")
    results = _start(
        u3k, _edit((tmp_path / "a.py", 0, 5, "total"), (closed, 0, 5, "total")), tmp_path
    )
    pane = _pending(u3k)
    closed.write_bytes(b"value = 3\n# other\n")  # another program wrote it
    pane.apply()
    assert pump(lambda: pane.session is not None and pane.session.stale is not None, timeout=5.0)
    assert "b.py" in pane.session.stale
    assert closed.read_bytes() == b"value = 3\n# other\n" and not results


def test_refresh_runs_the_request_again(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, tmp_path / "a.py", "value = 1\n")
    b = _open(u3k, tmp_path / "b.py", "value = 2\n")
    reruns: list[bool] = []
    results = _start(
        u3k,
        _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total")),
        tmp_path,
        rerun=lambda: reruns.append(True),
    )
    pane = _pending(u3k)
    b.AddText("x")
    pane.apply()
    pane._on_command({"type": "refresh"})
    assert reruns == [True] and not pane.pending
    assert results and results[0][0] is False and results[0][1].endswith("run it again")


def test_a_new_preview_replaces_the_open_one(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, tmp_path / "a.py", "value = 1\n")
    _open(u3k, tmp_path / "b.py", "value = 2\n")
    edit = _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total"))
    first = _start(u3k, edit, tmp_path)
    pane = _pending(u3k)
    old = pane.session
    second = _start(u3k, edit, tmp_path)
    assert pump(lambda: bool(first), timeout=5.0)
    assert first[0][0] is False and first[0][1] == "declined by the user"
    assert pump(lambda: pane.session is not None and pane.session is not old, timeout=5.0)
    assert not second
    pane.cancel()
    assert pump(lambda: bool(second), timeout=5.0)


def test_cancelling_paths_always_answer(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, tmp_path / "a.py", "value = 1\n")
    _open(u3k, tmp_path / "b.py", "value = 2\n")
    edit = _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total"))
    pane = u3k.edit_preview
    # the window / project switch
    r1 = _start(u3k, edit, tmp_path)
    _pending(u3k)
    pane.cancel_pending("the window was closed")
    assert r1 == [(False, "the window was closed", 0)]
    # a language server that stopped
    r2 = _start(u3k, edit, tmp_path, origin="server", server="pyright", stamps={})
    _pending(u3k)
    pane.server_stopped("other")
    assert pane.pending  # another server: untouched
    pane.server_stopped("pyright")
    assert r2 and r2[0][0] is False
    # the toggle command and the pane's close button
    r3 = _start(u3k, edit, tmp_path)
    _pending(u3k)
    assert u3k.run_command("view.toggle_edit_preview")
    assert r3 and not pane.pending and not u3k.panes.is_shown("edit_preview")
    r4 = _start(u3k, edit, tmp_path)
    _pending(u3k)
    pane.on_pane_closed()
    assert r4 and not pane.pending


def test_page_messages_are_validated(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, tmp_path / "a.py", "value = 1\n")
    _open(u3k, tmp_path / "b.py", "value = 2\n")
    results = _start(
        u3k, _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total")), tmp_path
    )
    pane = _pending(u3k)
    before = set(pane.session.checked)
    for junk in (None, "apply", {"type": "toggle"}, {"type": "toggle", "key": "x", "checked": 1}):
        pane._on_command(junk)
    pane._on_command({"type": "toggle", "key": "not-a-file", "checked": False})
    assert pane.session.checked == before and pane.pending and not results
    pane.cancel()


def test_edit_preview_context_key_and_commands_exist(u3k: Any) -> None:
    assert "edit_preview_focus" in u3k.context_keys()
    assert u3k.context_keys()["edit_preview_focus"] is False
    for cid in (
        "edit_preview.apply",
        "edit_preview.cancel",
        "edit_preview.select_all",
        "edit_preview.select_none",
        "view.toggle_edit_preview",
    ):
        assert u3k.app.registry.get(cid) is not None
