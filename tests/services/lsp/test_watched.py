"""File watcher events → workspace/didChangeWatchedFiles (services/lsp/watched.py)."""

from __future__ import annotations

from pathlib import Path

from untitled3000.core.watch import Changed, Created, Deleted, Moved, Rescan
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.globs import glob_match
from untitled3000.services.lsp.uris import path_to_uri
from untitled3000.services.lsp.watched import coalesce, file_changes

C, CH, D = T.FileChangeType.Created, T.FileChangeType.Changed, T.FileChangeType.Deleted


def test_tree_events_become_file_changes(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    assert file_changes(Created(a, 1, 1)) == [(path_to_uri(a), C)]
    assert file_changes(Changed(a, 1, 1)) == [(path_to_uri(a), CH)]
    assert file_changes(Deleted(a)) == [(path_to_uri(a), D)]
    assert file_changes(Moved(a, b, 1, 1)) == [(path_to_uri(a), D), (path_to_uri(b), C)]
    assert file_changes(Rescan(tmp_path)) == []


def test_coalesce_keeps_one_change_per_file() -> None:
    changes = [
        ("a", C),
        ("a", CH),  # created then changed: created
        ("b", C),
        ("b", D),  # created then deleted: nothing
        ("c", D),
        ("c", C),  # deleted then created: changed
        ("d", CH),
        ("d", CH),
    ]
    assert coalesce(changes) == [("a", C), ("c", CH), ("d", CH)]


def test_a_bad_glob_from_a_server_matches_nothing() -> None:
    assert glob_match("**/*.[z-a]", "x/a.py") is False
    assert glob_match("**/*.py", "x/a.py") is True
