"""Web panes declared in ``plugin.json`` (``contributes.panes``, Plugin API 1.2.0) without
windows: ``ctx.web_pane`` with a declared id, the panes the editor makes after ``activate``,
the palette list, and the host's View menu entries / restoring a pane the layout shows.
The manifest rules: ``tests/vectors/plugin_manifest/panes.json``; in the real editor:
``test_plugin_declared_panes_ui.py`` (GUI)."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.plugin_helpers import FIXTURES
from tests.ui.test_plugin_web_model import FakeHost
from untitled3000.core.plugin_manifest import PaneContribution, parse_manifest
from untitled3000.ui.plugins.contributions import PluginContributions
from untitled3000.ui.plugins.wx_api import PluginRuntime


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    dest = tmp_path / "webdemo"
    shutil.copytree(FIXTURES / "webdemo", dest)
    return dest


def runtime(host: FakeHost, path: Path, *panes: PaneContribution) -> PluginRuntime:
    by_id = {p.id: p for p in panes}
    manifest = SimpleNamespace(version="1.0.0", web_wasm=False, panes=panes, pane=by_id.get)
    record = SimpleNamespace(name="webdemo", manifest=manifest, path=path)
    return PluginRuntime(host, record)  # type: ignore[arg-type]


RESULTS = PaneContribution("results", "Results", "web/index.html", "bottom")


def test_web_pane_of_a_declared_id(plugin: Path) -> None:
    host = FakeHost()
    rt = runtime(host, plugin, RESULTS)
    pane: Any = rt.web_pane("results")  # no title: the manifest's
    assert pane.title == "Results" and pane.placement == "bottom" and pane.entry == "index.html"
    assert not pane.menu  # the host has its View entry (from the manifest)
    assert rt.web_pane("results", title="Other") is pane  # exists: the same pane
    with pytest.raises(ValueError, match="title"):
        rt.web_pane("other")  # not declared: a title is needed
    other: Any = rt.web_pane("other", title="Other")
    assert other.menu and other.placement == "right"


def test_declared_arguments_can_be_overridden(plugin: Path) -> None:
    host = FakeHost()
    rt = runtime(host, plugin, RESULTS)
    pane: Any = rt.web_pane("results", title="Query Results", placement="right")
    assert pane.title == "Query Results" and pane.placement == "right"


def test_the_editor_makes_the_declared_panes_after_activate(plugin: Path) -> None:
    host = FakeHost()
    broken = PaneContribution("broken", "Broken", "web/missing.html")
    schema = PaneContribution("schema", "Schema", "web/index.html", "left")
    rt = runtime(host, plugin, RESULTS, broken, schema)
    mine = rt.web_pane("results", title="Mine")  # made by the plugin in activate
    host.ui.web.create_declared(rt)
    panes = host.ui.web.panes
    assert sorted(panes) == ["webdemo.results", "webdemo.schema"]
    assert panes["webdemo.results"] is mine  # left as the plugin made it
    assert panes["webdemo.schema"].placement == "left"
    assert host.log.lines[-1][1:] == (
        "error",
        "declared pane 'broken': entry 'web/missing.html' does not exist in the plugin folder",
    )
    rt.dispose()
    assert host.ui.web.panes == {}


def test_palette_lists_declared_panes_of_plugins_not_running(plugin: Path) -> None:
    host = FakeHost()
    host.declared = [("webdemo.results", "Results"), ("sql.schema", "Schema")]
    rt = runtime(host, plugin, RESULTS)
    rt.web_pane("results", title="Live title")
    assert host.ui.web.titles() == [("sql.schema", "Schema"), ("webdemo.results", "Live title")]


def test_toggle_of_a_declared_pane_starts_the_plugin(plugin: Path) -> None:
    host = FakeHost()
    toggled: list[Any] = []

    def activate() -> None:  # what the host does: activate(), then create_declared
        rt = runtime(host, plugin, RESULTS)
        host.ui.web.create_declared(rt)
        pane: Any = host.ui.web.panes["webdemo.results"]
        pane.toggle = toggled.append

    host.on_activate = activate
    frame: Any = SimpleNamespace()
    assert host.ui.web.toggle(frame, "webdemo.results")
    assert host.activated == ["webdemo"]
    assert toggled == [frame]


# -- the host: menu entries, restoring a shown pane ------------------------------------------
def _record(name: str, state: str, panes: list[dict[str, Any]]) -> Any:
    manifest = parse_manifest(
        {"name": name, "version": "1.0.0", "entry": "m:f", "contributes": {"panes": panes}}
    )
    return SimpleNamespace(
        name=name, manifest=manifest, contributed=state != "disabled", state=state
    )


def _host(*records: Any) -> Any:
    host: Any = SimpleNamespace(records={r.name: r for r in records}, activated=[])
    host.contributions = PluginContributions(host)
    host.activate = lambda name, reason: host.activated.append((name, reason)) or True
    return host


def test_view_menu_entries_for_declared_panes() -> None:
    host = _host(
        _record("sql", "inactive", [{"id": "results", "title": "Results"}]),
        _record("off", "disabled", [{"id": "x", "title": "X"}]),
    )
    entries = host.contributions.menu_contributions()
    assert [(e.menu, e.command, dict(e.args), e.caption) for e in entries] == [
        ("View", "plugins.toggle_pane", {"pane": "sql.results"}, "Results")
    ]


def test_a_layout_that_shows_a_declared_pane_starts_its_plugin() -> None:
    host = _host(
        _record("sql", "inactive", [{"id": "a", "title": "A"}, {"id": "results", "title": "R"}]),
        _record("other", "inactive", [{"id": "x", "title": "X"}]),
        _record("running", "active", [{"id": "y", "title": "Y"}]),
    )
    shown = {"plugin.sql.results", "plugin.running.y"}
    frame = SimpleNamespace(panes=SimpleNamespace(absent_shown=lambda name: name in shown))
    host.contributions.restore_declared_panes(frame)  # type: ignore[arg-type]
    assert host.activated == [("sql", "on_pane:sql.results")]
