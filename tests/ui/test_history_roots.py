"""Review A1-6: the history's worker threads read the open project roots from a snapshot made
on the GUI thread, never by walking the windows themselves (no windows are opened here)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from untitled3000.ui.app import Application


def _window(root: Path | None, *parked: Path | None) -> Any:
    warm = {str(i): SimpleNamespace(root=r) for i, r in enumerate(parked)}
    return SimpleNamespace(project_root=root, workspace=SimpleNamespace(warm=warm))


class _Windows(list[Any]):
    """Fails when a worker walks the windows (what the snapshot is for)."""

    walked = False

    def __iter__(self) -> Any:
        type(self).walked = True
        return super().__iter__()


def test_worker_threads_read_the_snapshot_only(tmp_path: Path) -> None:
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    app: Any = SimpleNamespace(_history_roots_snapshot=())
    app.windows = _Windows([_window(a, b, None), _window(None, c)])
    Application.refresh_history_roots(app)  # the GUI thread
    assert _Windows.walked
    _Windows.walked = False
    assert Application._history_roots(app) == (a, b, c)  # pyright: ignore[reportPrivateUsage]
    assert not _Windows.walked  # a worker never touches the windows
    app.windows.append(_window(tmp_path / "d"))  # changes become visible at the next refresh
    assert Application._history_roots(app) == (a, b, c)  # pyright: ignore[reportPrivateUsage]
    Application.refresh_history_roots(app)
    assert Application._history_roots(app)[-1] == tmp_path / "d"  # pyright: ignore[reportPrivateUsage]
