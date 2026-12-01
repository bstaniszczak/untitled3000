"""Tabs and unsaved text across project switches and closing (review items D-20, D-21,
D-25, D-26)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump, wait_project
from untitled3000.core.events import BufferClosed
from untitled3000.core.settings import parse_settings_object


def _settings(frame: Any, values: dict[str, Any]) -> None:
    frame.app.settings.set_layer("user", parse_settings_object(values))


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


def _projects(tmp_path: Path, *names: str) -> list[Path]:
    out = []
    for n in names:
        (tmp_path / n).mkdir()
        (tmp_path / n / f"{n}.txt").write_bytes(f"{n}\n".encode())
        out.append(tmp_path / n)
    return out


def test_freed_workspace_tells_plugins_its_tabs_closed(u3k: Any, tmp_path: Path) -> None:
    # D-25: tabs dropped with a parked project never sent BufferClosed
    a, b, c = _projects(tmp_path, "pa", "pb", "pc")
    _settings(u3k, {"projects": {"keep_warm": 1}})
    closed: list[str] = []
    u3k.app.bus.on(BufferClosed, lambda e: closed.append(Path(e.path).name))
    u3k.workspace.load(a)
    wait_project(u3k)
    _open(u3k, a / "pa.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    u3k.workspace.switch(c)  # pa falls out of the warm set
    wait_project(u3k)
    assert pump(lambda: "pa.txt" in closed)


def test_parked_workspace_catches_up_with_settings(u3k: Any, tmp_path: Path) -> None:
    # D-26: a project parked during a settings change came back with the old font / tabs
    a, b = _projects(tmp_path, "sa", "sb")
    u3k.workspace.load(a)
    wait_project(u3k)
    view = _open(u3k, a / "sa.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    _settings(u3k, {"editor": {"tab_size": 7}})
    assert view.GetTabWidth() != 7  # parked: not configured yet
    u3k.workspace.switch(a)
    wait_project(u3k)
    assert u3k.views() == [view]
    assert view.GetTabWidth() == 7
