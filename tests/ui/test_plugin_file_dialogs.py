"""``window.save_file_dialog`` / ``open_file_dialog`` (Plugin API 1.3.0) in the real editor,
through the built-in ``line_tools`` plugin's ``ctx``; the dialog is answered through
``ui/dialogs.ask_file_paths``. The rules (filters, start folder, extension):
``tests/vectors/plugin_host/file_dialog.json``."""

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


# == file dialogs ===============================================================================
class Asked:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def __call__(self, parent: Any, **kw: Any) -> Any:
        self.calls.append({"parent": parent, **kw})
        return self.answer


def test_save_dialog_opens_later_and_returns_the_path(
    u3k: Any, rt: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs

    root = tmp_path / "proj"
    (root / "out").mkdir(parents=True)
    u3k.open_folder(root)
    wait_project(u3k)
    asked = Asked(([str(root / "out" / "model")], 0))
    monkeypatch.setattr(dialogs, "ask_file_paths", asked)
    window = rt.window
    pending = window.save_file_dialog(
        title="Export", default_path="out/part.step", filters=[("STEP", "*.step;*.stp")]
    )
    assert not asked.calls  # never inside the plugin's call
    path = _done(pending)
    assert asked.calls[0]["parent"] is u3k
    assert asked.calls[0]["mode"] == "save" and asked.calls[0]["title"] == "Export"
    assert Path(asked.calls[0]["folder"]) == root / "out"
    assert asked.calls[0]["name"] == "part.step"
    assert asked.calls[0]["wildcard"] == "STEP (*.step;*.stp)|*.step;*.stp"
    assert path == root / "out" / "model"  # two globs: no extension added
    asked.answer = ([str(root / "out" / "model")], 0)
    path = _done(window.save_file_dialog(default_path="out", filters=[("STEP", "*.step")]))
    assert path == root / "out" / "model.step"
    assert Path(asked.calls[1]["folder"]) == root / "out" and asked.calls[1]["name"] == ""


def test_open_dialog_multiple_cancel_and_then(
    u3k: Any, rt: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs

    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    asked = Asked(([str(a), str(b)], 0))
    monkeypatch.setattr(dialogs, "ask_file_paths", asked)
    window = rt.window
    got: list[Any] = []
    window.open_file_dialog(default_path=str(tmp_path), multiple=True).then(got.append)
    assert pump(lambda: bool(got), timeout=10)
    assert got == [[a, b]] and asked.calls[0]["multiple"] is True
    assert _done(window.open_file_dialog()) == a  # one path without multiple
    asked.answer = None  # cancelled
    assert _done(window.open_file_dialog(title="Pick")) is None
    with pytest.raises(TypeError):
        window.open_file_dialog(multiple="yes")
    with pytest.raises(ValueError):
        window.open_file_dialog(filters=[("A|B", "*.a")])
    with pytest.raises(TypeError):
        window.save_file_dialog(default_path=3)


def test_dialog_result_is_none_when_the_plugin_stopped(
    u3k: Any, host: Any, rt: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs

    asked = Asked(([__file__], 0))
    monkeypatch.setattr(dialogs, "ask_file_paths", asked)
    pending = rt.window.open_file_dialog()
    host.deactivate(PLUGIN)
    assert _done(pending) is None and not asked.calls
