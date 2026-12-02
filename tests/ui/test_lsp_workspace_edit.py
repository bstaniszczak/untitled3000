"""Applying a language server's WorkspaceEdit in the editor (ui/lsp/features.py with
core/workspace_edit.py): never on changed text, closed files written in the background,
server-started edits limited; an edit of several files waits in the Edit Preview pane
(tests/ui/test_edit_preview_ui.py)."""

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


def _apply(
    feats: Any, edit: dict[str, Any], decide: str | None = None, **kw: Any
) -> tuple[bool, str | None, int]:
    """Apply; ``decide`` ("apply" / "cancel"): the user's answer in the Edit Preview pane
    that an edit of several files opens."""
    results: list[tuple[bool, str | None, int]] = []
    feats.apply_workspace_edit(edit, on_done=lambda *r: results.append(r), **kw)
    if decide is not None:
        pane = feats.frame.edit_preview
        assert pump(lambda: pane.pending, timeout=5.0)
        getattr(pane, decide)()
    assert pump(lambda: bool(results), timeout=5.0)
    return results[0]


def test_an_edit_for_changed_text_is_refused(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, tmp_path / "a.py", "value = 1\n")
    feats = u3k.lsp.features
    snapshot = feats.snapshot()  # the request starts …
    view.AddText("# typed meanwhile ")  # … the user types …
    ok, failure, _ = _apply(
        feats, _edit((tmp_path / "a.py", 0, 5, "total")), root=tmp_path, snapshot=snapshot
    )
    assert not ok and failure is not None and failure.endswith("the file changed — run it again")
    assert view.GetText() == "# typed meanwhile value = 1\n"  # before: "total" landed mid-text


def test_open_tab_and_closed_file_together(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, tmp_path / "a.py", "value = 1\n")
    closed = tmp_path / "b.py"
    closed.write_bytes(b"value = 2\r\n")  # CRLF kept
    feats = u3k.lsp.features
    edit = _edit((tmp_path / "a.py", 0, 5, "total"), (closed, 0, 5, "total"))
    # a rename of two files waits in the Edit Preview pane; Cancel changes nothing
    ok, failure, _ = _apply(feats, edit, "cancel", root=tmp_path, snapshot=feats.snapshot())
    assert not ok and failure == "declined by the user"
    assert not u3k.edit_preview.pending and not u3k.panes.is_shown("edit_preview")
    assert view.GetText() == "value = 1\n" and closed.read_bytes() == b"value = 2\r\n"
    ok, failure, files = _apply(feats, edit, "apply", root=tmp_path, snapshot=feats.snapshot())
    assert ok, failure
    assert files == 2
    assert view.GetText() == "total = 1\n"
    assert closed.read_bytes() == b"total = 2\r\n"
    view.Undo()  # one undo step for the tab
    assert view.GetText() == "value = 1\n"


def test_a_closed_file_outside_the_project_is_never_written(u3k: Any, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    view = _open(u3k, root / "a.py", "value = 1\n")
    outside = tmp_path / "elsewhere.py"
    outside.write_bytes(b"value = 2\n")
    feats = u3k.lsp.features
    edit = _edit((root / "a.py", 0, 5, "total"), (outside, 0, 5, "total"))
    ok, failure, _ = _apply(feats, edit, root=root, snapshot=feats.snapshot())
    assert not ok and failure is not None and "outside the project" in failure
    assert outside.read_bytes() == b"value = 2\n"
    assert view.GetText() == "value = 1\n"  # all or nothing


def test_server_edits_ask_first_and_write_only_in_trusted_folders(u3k: Any, tmp_path: Path) -> None:
    a = _open(u3k, tmp_path / "a.py", "value = 1\n")
    b = _open(u3k, tmp_path / "b.py", "value = 2\n")
    feats = u3k.lsp.features
    edit = _edit((tmp_path / "a.py", 0, 5, "total"), (tmp_path / "b.py", 0, 5, "total"))
    ok, failure, _ = _apply(feats, edit, "cancel", origin="server", root=tmp_path, stamps={})
    assert not ok and failure == "declined by the user"
    assert a.GetText() == "value = 1\n" and b.GetText() == "value = 2\n"
    ok, failure, _ = _apply(feats, edit, "apply", origin="server", root=tmp_path, stamps={})
    assert ok, failure
    assert a.GetText() == "total = 1\n" and b.GetText() == "total = 2\n"
    # a closed file: only when the folder is trusted
    closed = tmp_path / "c.py"
    closed.write_bytes(b"value = 3\n")
    one = _edit((closed, 0, 5, "total"))
    if not u3k.app.trust.is_trusted(tmp_path):
        ok, failure, _ = _apply(feats, one, origin="server", root=tmp_path, stamps={})
        assert not ok and failure is not None and "not trusted" in failure
        assert closed.read_bytes() == b"value = 3\n"
        u3k.app.trust.trust(tmp_path)
    ok, failure, _ = _apply(feats, one, origin="server", root=tmp_path, stamps={})
    assert ok, failure
    assert closed.read_bytes() == b"total = 3\n"


def test_server_edit_for_text_typed_since_is_refused(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, tmp_path / "a.py", "value = 1\n")
    uri = path_to_uri(tmp_path / "a.py")
    stamp = view.change_counter  # the text the server has
    view.AddText("x")
    feats = u3k.lsp.features
    edit = _edit((tmp_path / "a.py", 0, 5, "total"))
    ok, failure, _ = _apply(feats, edit, origin="server", root=tmp_path, stamps={uri: stamp})
    assert not ok and failure is not None and "changed" in failure
    assert view.GetText() == "xvalue = 1\n"
