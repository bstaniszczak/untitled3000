"""Local history in the window (ui/history, hooks in ui/documents.py). GUI tests: written
for CI, not run locally."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from tests.ui.conftest import pump
from untitled3000.core.paths import normalize_path


def _open(u3k: Any, path: Path) -> Any:
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(normalize_path(path)) is not None)
    return u3k.find_view(normalize_path(path))


def _timeline(u3k: Any, path: Path) -> list[Any]:
    return u3k.app.history_recorder.history.store_for(path).timeline(path)


def _project(u3k: Any, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    u3k.open_folder(root)
    return root


def test_save_creates_snapshots_and_keeps_the_previous_content(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    f = root / "a.py"
    f.write_text("old\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("new\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    assert {e.reason for e in _timeline(u3k, f)} == {"save"}


def test_disabled_history_records_nothing(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    from untitled3000.core.settings import parse_settings_object

    u3k.app.settings.set_layer("user", parse_settings_object({"history": {"enabled": False}}))
    f = root / "a.py"
    f.write_text("old\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("new\n")
    assert u3k.save_view(view)
    assert pump(lambda: view.buffer.path is not None and not view.dirty)
    time.sleep(0.3)
    assert _timeline(u3k, f) == []


def test_panel_lists_versions_and_opens_the_diff(
    u3k: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    root = _project(u3k, tmp_path)
    f = root / "a.py"
    f.write_text("one\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("two\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    shown: list[Any] = []
    monkeypatch.setattr(
        type(u3k.quick_panel()), "show", lambda self, items, cb, **kw: shown.append((items, cb))
    )
    assert u3k.run_command("history.show_file")
    assert pump(lambda: bool(shown))
    items, pick = shown[0]
    assert len(items) == 2 and items[0].hint == "Save"
    from untitled3000.ui import diffview

    monkeypatch.setattr("untitled3000.ui.history.actions._ctrl_down", lambda: False)
    pick(items[1])  # the oldest: "one"
    assert pump(lambda: diffview.active_tab(u3k) is not None)
    assert u3k.context_keys()["history_diff"] is True


def test_restore_version_is_one_undo_step(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    f = root / "a.py"
    f.write_text("one\ntwo\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("changed\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    oldest = _timeline(u3k, f)[-1]
    from untitled3000.ui.history import actions

    actions.restore_version(u3k, f, oldest)
    assert pump(lambda: view.get_text() == "one\ntwo\n")
    assert view.dirty
    view.Undo()
    assert view.get_text() == "changed\n"  # one undo step


def _history_diff(u3k: Any, f: Path, entry: Any) -> Any:
    from untitled3000.ui import diffview
    from untitled3000.ui.history import actions

    actions.open_diff(u3k, f, entry)
    assert pump(lambda: diffview.active_tab(u3k) is not None)
    tab = diffview.active_tab(u3k)
    assert tab is not None
    assert pump(lambda: tab.controller.doc is not None and tab.controller.inits > 0)
    return tab


def test_restore_hunk_command_is_one_undo_step(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    f = root / "a.py"
    old = "".join(f"line {i}\n" for i in range(1, 31))
    f.write_text(old, encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text(old.replace("line 3\n", "THREE\n").replace("line 25\n", "TWENTYFIVE\n"))
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    tab = _history_diff(u3k, f, _timeline(u3k, f)[-1])
    assert u3k.context_keys()["history_diff"] is True
    assert tab.controller.caps["restore"] is True
    row = next(i for i, r in enumerate(tab.controller.doc.rows) if r.text == "THREE")
    tab.controller.cursor = row
    assert u3k.run_command("history.restore_hunk")
    assert pump(lambda: "line 3\n" in view.get_text(), timeout=5)
    assert view.get_text() == old.replace("line 25\n", "TWENTYFIVE\n")  # the other hunk stays
    assert view.dirty
    view.Undo()
    assert "THREE" in view.get_text() and "TWENTYFIVE" in view.get_text()  # one undo step
    assert pump(lambda: tab.controller.busy is False)


def test_restore_hunk_opens_a_file_that_is_not_open(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    f = root / "b.py"
    f.write_text("one\ntwo\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("ONE\ntwo\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    oldest = _timeline(u3k, f)[-1]
    u3k.docs.close_view(view)
    tab = _history_diff(u3k, f, oldest)
    tab.controller.apply_rows("restore", hunk=0)
    assert pump(lambda: u3k.find_view(normalize_path(f)) is not None, timeout=5)
    reopened = u3k.find_view(normalize_path(f))
    assert pump(lambda: reopened.get_text() == "one\ntwo\n", timeout=5)
    assert reopened.dirty


def test_restore_hunk_from_the_text_fallback(u3k: Any, tmp_path: Path) -> None:
    from untitled3000.core.settings import parse_settings_object

    u3k.app.settings.set_layer("user", parse_settings_object({"diff": {"web_view": False}}))
    root = _project(u3k, tmp_path)
    f = root / "c.py"
    f.write_text("a\nb\nc\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("a\nB\nc\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    from untitled3000.ui.history import actions

    actions.open_diff(u3k, f, _timeline(u3k, f)[-1])
    assert pump(lambda: u3k.active_view() is not None and u3k.context_keys()["history_diff"])
    text_view = u3k.active_view()
    lines = text_view.get_text().splitlines()
    text_view.GotoLine(next(i for i, x in enumerate(lines) if x.startswith("-b")))
    assert u3k.run_command("history.restore_hunk")
    assert pump(lambda: view.get_text() == "a\nb\nc\n", timeout=5)


def test_restore_deleted_file_opens_an_unsaved_tab(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    f = root / "gone.py"
    f.write_text("keep me\n", encoding="utf-8")
    view = _open(u3k, f)
    view.replace_all_text("keep me!\n")
    assert u3k.save_view(view)
    assert pump(lambda: len(_timeline(u3k, f)) == 2, timeout=5)
    u3k.docs.close_view(view)
    f.unlink()
    store = u3k.app.history_recorder.history
    from untitled3000.core.async_bridge import run_async
    from untitled3000.ui.history import actions

    found: list[Any] = []
    run_async(u3k.app.runtime, u3k.app.dispatcher, store.deleted_files(root), on_done=found.extend)
    assert pump(lambda: bool(found), timeout=5)
    actions.restore_deleted(u3k, found[0])
    assert pump(lambda: u3k.find_view(normalize_path(f)) is not None, timeout=5)
    restored = u3k.find_view(normalize_path(f))
    assert pump(lambda: restored.get_text() == "keep me!\n")
    assert restored.dirty and not f.exists()
