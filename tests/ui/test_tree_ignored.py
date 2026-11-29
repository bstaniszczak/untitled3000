"""Files tree: ignored entries greyed out / hidden / shown (``files.tree_ignored``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump, wait_project
from untitled3000.core.settings import parse_settings_object


def _children(sb: Any, item: Any) -> list[str]:
    out = []
    child, cookie = sb.tree.GetFirstChild(item)
    while child.IsOk():
        out.append(sb.tree.GetItemText(child))
        child, cookie = sb.tree.GetNextChild(item, cookie)
    return out


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".git" / "info").mkdir(parents=True)
    (root / ".git" / "info" / "exclude").write_text(".claude/\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\nbuild/\n", encoding="utf-8")
    (root / ".claude").mkdir()
    (root / ".claude" / "notes.md").write_bytes(b"")
    (root / "build" / "out").mkdir(parents=True)
    (root / "build" / "app.exe").write_bytes(b"")
    (root / "__pycache__").mkdir()
    (root / "a.py").write_bytes(b"")
    (root / "x.log").write_bytes(b"")
    return root


def _set_mode(u3k: Any, mode: str) -> None:
    u3k.app.settings.set_layer("user", parse_settings_object({"files": {"tree_ignored": mode}}))


def test_ignored_entries_are_dimmed_by_default(u3k: Any, tmp_path: Path) -> None:
    root = _project(tmp_path)
    u3k.open_folder(root)
    wait_project(u3k)
    sb = u3k.sidebar
    want = [".claude", "build", ".gitignore", "a.py", "x.log"]  # never .git / __pycache__
    assert pump(lambda: _children(sb, sb.root_item) == want)
    assert sb.is_dimmed(root / ".claude") is True  # .git/info/exclude
    assert sb.is_dimmed(root / "build") is True  # .gitignore, a folder
    assert sb.is_dimmed(root / "x.log") is True
    assert sb.is_dimmed(root / "a.py") is False
    dim = sb.colour_of(root / "x.log")
    assert dim is not None and dim != sb.colour_of(root / "a.py")
    sb.tree.Expand(sb.find_item(root / "build"))  # the children of an ignored folder
    assert pump(lambda: _children(sb, sb.find_item(root / "build")) == ["out", "app.exe"])
    assert sb.is_dimmed(root / "build" / "out") and sb.is_dimmed(root / "build" / "app.exe")
    # Goto Anything / Find in Files keep skipping them
    pidx = u3k.project_index
    assert pump(lambda: pidx.index.ready)
    paths = set(pidx.index.paths())
    assert "a.py" in paths
    assert not {"x.log", "build/app.exe", ".claude/notes.md"} & paths


def test_mode_changes_refresh_the_tree_live(u3k: Any, tmp_path: Path) -> None:
    root = _project(tmp_path)
    u3k.open_folder(root)
    wait_project(u3k)
    sb = u3k.sidebar
    assert pump(lambda: "x.log" in _children(sb, sb.root_item))
    _set_mode(u3k, "hide")
    assert pump(lambda: _children(sb, sb.root_item) == [".gitignore", "a.py"])
    _set_mode(u3k, "show")
    assert pump(
        lambda: _children(sb, sb.root_item) == [".claude", "build", ".gitignore", "a.py", "x.log"]
    )
    assert sb.is_dimmed(root / "x.log") is False
    assert sb.colour_of(root / "x.log") == sb.colour_of(root / "a.py")
    sb.tree.Expand(sb.find_item(root / "build"))
    assert pump(lambda: sb.is_dimmed(root / "build" / "app.exe") is False)
    _set_mode(u3k, "dim")
    assert pump(lambda: sb.is_dimmed(root / "build" / "app.exe") is True)  # re-listed below
    assert sb.is_dimmed(root / "x.log") is True
    assert sb.tree.IsExpanded(sb.find_item(root / "build"))  # expansion kept
