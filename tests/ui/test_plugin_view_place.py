"""``View.window`` / ``View.project_root`` (Plugin API 1.3.0) in the real editor."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000 import api

PLUGIN = "line_tools"


@pytest.fixture
def host(u3k: Any) -> Any:
    h = u3k.app.plugins
    h.start(defer=False)
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


@pytest.fixture
def rt(host: Any) -> Any:
    assert host.activate(PLUGIN)
    return host.records[PLUGIN].runtime


def _done(pending: api.Pending[Any], timeout: float = 10.0) -> Any:
    assert pump(lambda: pending.done, timeout=timeout)
    return pending.result()


# == the view's window and project ==============================================================
def test_view_knows_its_window_and_project(u3k: Any, rt: Any, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.txt").write_text("a", encoding="utf-8")
    u3k.open_folder(root)
    wait_project(u3k)
    opened: list[api.View] = []
    rt.window.open_file(root / "a.txt", then=opened.append)
    assert pump(lambda: bool(opened), timeout=10)
    view = opened[0]
    assert view.window is not None and view.window.project_root == root
    assert view.project_root == root
    untitled = rt.window.new_file("x")
    assert untitled.project_root == root and untitled.window is not None
