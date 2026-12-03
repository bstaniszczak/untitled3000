"""The project's session in ``.untitled/local/`` with a real window (``core/project_state``):
written there, hidden from the Files tree, restored, and a foreign one restored as views."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.ui.conftest import pump, wait_project, wait_tabs
from untitled3000.core.paths import normalize_path
from untitled3000.core.session import session_key


def _project(tmp_path: Path) -> Path:
    root = normalize_path(tmp_path / "proj")
    (root / "src").mkdir(parents=True)
    (root / "a.py").write_bytes(b"x = 1\n")
    return root


def test_session_is_saved_into_the_project_and_restored(u3k: Any, tmp_path: Path) -> None:
    root = _project(tmp_path)
    u3k.workspace.load(root)
    wait_project(u3k)
    u3k.open_file(root / "a.py")
    # the file is read asynchronously: wait_tabs alone passes while no tab exists yet
    assert pump(lambda: (v := u3k.active_view()) is not None and v.buffer.path == root / "a.py")
    assert u3k.workspace.try_save_sync() is None
    local = root / ".untitled" / "local"
    doc = json.loads((local / "session.json").read_text(encoding="utf-8"))
    assert doc["misc"]["pane_layout"] and doc["signature"]
    assert (local / ".gitignore").is_file()
    data = u3k.app.paths.sessions_dir / session_key(root)
    assert not (data / "session.json").exists()
    session, _ = u3k.app.sessions.load(root)
    assert [v.path for v in session.views()] == [root / "a.py"]


def test_the_files_tree_never_shows_the_local_folder(u3k: Any, tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / ".untitled" / "local").mkdir(parents=True)
    (root / ".untitled" / "local" / "session.json").write_text("{}", encoding="utf-8")
    (root / ".untitled" / "project.json").write_text("{}", encoding="utf-8")
    u3k.workspace.load(root)
    wait_project(u3k)
    sb = u3k.sidebar
    assert sb is not None
    sb.expand_relative([".untitled"])
    wait_project(u3k)
    assert sb.find_item(root / ".untitled" / "local") is None


def test_a_foreign_session_does_not_show_the_terminal_pane(u3k: Any, tmp_path: Path) -> None:
    root = _project(tmp_path)
    local = root / ".untitled" / "local"
    local.mkdir(parents=True)
    doc = {
        "version": 1,
        "project_root": "/somewhere/else",
        "groups": [{"tabs": [{"path": "/somewhere/else/a.py"}], "active": 0}],
        "misc": {"pane_layout": "layout2|name=terminal;caption=Terminal;state=0|"},
    }
    (local / "session.json").write_text(json.dumps(doc), encoding="utf-8")
    # the fixture trusts tmp_path; a trusted folder restores a foreign session's pane layout
    u3k.app.trust.store.untrust(root)
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    assert u3k.active_view().buffer.path == root / "a.py"  # rebased into the project
    assert not u3k.panes.is_shown("terminal")
