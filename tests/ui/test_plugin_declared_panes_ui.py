"""A web pane declared in ``plugin.json`` (``contributes.panes``, Plugin API 1.2.0) in the real
editor: the fixture plugin ``webdemo`` published without ``on_startup`` and with its pane
declared — the View menu entry is there before the plugin runs, toggling the pane starts the
plugin and shows the pane. Without windows: ``test_plugin_declared_panes.py``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.plugin_helpers import FIXTURES, GIT, PluginRepo, isolated_git_env
from tests.ui.conftest import pump
from untitled3000.core import jsonc

pytestmark = pytest.mark.gui

KEY = "webdemo.demo"
PANE = "plugin.webdemo.demo"


def _view_menu_labels(frame: Any) -> list[str]:
    bar = frame.GetMenuBar()
    view = bar.GetMenu(bar.FindMenu("View"))
    return [i.GetItemLabelText() for i in view.GetMenuItems()]


@pytest.fixture
def lazy_webdemo(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``webdemo`` installed, not running (no ``on_startup``), its pane declared."""
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    host = u3k.app.plugins
    host.start(defer=False)
    manifest = jsonc.loads((FIXTURES / "webdemo" / "plugin.json").read_text(encoding="utf-8"))
    contributes = dict(manifest["contributes"])
    contributes["panes"] = [
        {"id": "demo", "title": "Declared Demo", "entry": "web/index.html", "placement": "bottom"}
    ]
    repo = PluginRepo(tmp_path / "remote", "webdemo")
    repo.publish("1.0.0", activation=[], contributes=contributes)
    mgr = host.manager
    assert mgr.install(repo.url)
    assert pump(lambda: not mgr.busy, timeout=30)
    yield host
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_declared_pane_toggles_before_the_plugin_runs(u3k: Any, lazy_webdemo: Any) -> None:
    frame = u3k
    host = lazy_webdemo
    assert host.records["webdemo"].state == "inactive"
    assert not frame.panes.pane(PANE).IsOk()  # no pane while the plugin is not running
    assert _view_menu_labels(frame).count("Declared Demo") == 1  # ... but its menu entry
    assert (KEY, "Declared Demo") in host.ui.web.titles()
    assert frame.run_command("plugins.toggle_pane", {"pane": KEY})
    assert host.records["webdemo"].state == "active"  # started by the toggle
    assert frame.panes.pane(PANE).IsOk()
    assert frame.panes.is_shown(PANE)
    # the plugin made the pane in activate (its own title); one View entry, the manifest's
    assert _view_menu_labels(frame).count("Declared Demo") == 1
    assert "Web Demo" not in _view_menu_labels(frame)
    assert frame.run_command("plugins.toggle_pane", {"pane": KEY})
    assert not frame.panes.is_shown(PANE)
