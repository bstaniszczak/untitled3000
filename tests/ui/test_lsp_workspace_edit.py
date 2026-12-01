"""Applying a language server's WorkspaceEdit in the editor (ui/lsp/features.py with
core/workspace_edit.py): never on changed text, closed files written in the background."""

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


def _apply(feats: Any, edit: dict[str, Any], **kw: Any) -> tuple[bool, str | None, int]:
    results: list[tuple[bool, str | None, int]] = []
    feats.apply_workspace_edit(edit, on_done=lambda *r: results.append(r), **kw)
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
    ok, failure, files = _apply(feats, edit, root=tmp_path, snapshot=feats.snapshot())
    assert ok, failure
    assert files == 2
    assert view.GetText() == "total = 1\n"
    assert closed.read_bytes() == b"total = 2\r\n"
    view.Undo()  # one undo step for the tab
    assert view.GetText() == "value = 1\n"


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
