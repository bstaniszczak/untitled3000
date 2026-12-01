"""The LSP hub forwards the project's file changes to its servers in batches (ui/lsp/hub.py;
no wx needed)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000.core.watch import Changed, Created, Deleted, Rescan
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.uris import path_to_uri
from untitled3000.ui.lsp.hub import LspHub, ProjectLsp

C, CH = T.FileChangeType.Created, T.FileChangeType.Changed


class _Timer:
    def __init__(self, fn: Any) -> None:
        self.fn = fn
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _Dispatcher:
    def __init__(self) -> None:
        self.timers: list[_Timer] = []

    def call_later(self, delay: float, fn: Any) -> _Timer:
        t = _Timer(fn)
        self.timers.append(t)
        return t


class _Manager:
    def __init__(self) -> None:
        self.sent: list[list[tuple[str, int]]] = []

    def files_changed(self, changes: list[tuple[str, int]]) -> None:
        self.sent.append(list(changes))


class _App:
    def __init__(self) -> None:
        self.dispatcher = _Dispatcher()


def test_hub_batches_the_projects_file_changes(tmp_path: Path) -> None:
    app = _App()
    hub = LspHub(app)  # type: ignore[arg-type]
    manager = _Manager()
    proj = ProjectLsp(tmp_path, manager)  # type: ignore[arg-type]
    hub.projects[str(tmp_path).casefold()] = proj
    a, b = tmp_path / "a.py", tmp_path / "pyproject.toml"
    hub.tree_event(tmp_path, Created(a, 1, 1))
    hub.tree_event(tmp_path, Changed(a, 2, 2))
    hub.tree_event(tmp_path, Changed(b, 2, 2))
    hub.tree_event(tmp_path / "other", Changed(b, 2, 2))  # no server runs there
    hub.tree_event(tmp_path, Rescan(tmp_path))
    assert len(app.dispatcher.timers) == 1 and manager.sent == []  # one batch, later
    app.dispatcher.timers[0].fn()
    assert manager.sent == [[(path_to_uri(a), C), (path_to_uri(b), CH)]]
    # released projects send nothing more
    hub.tree_event(tmp_path, Deleted(a))
    del hub.projects[str(tmp_path).casefold()]
    app.dispatcher.timers[-1].fn()
    assert len(manager.sent) == 1
