"""Plugin tree views (Plugin API 1.3.0) on the host's side, without windows: declared views in
the View menu, a layout that shows one starts its plugin, the context menu entries of every
plugin, *Plugins: Toggle Pane* for a view, the per-window states for the session. In the
real editor: ``test_plugin_trees_ui.py`` (GUI)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from tests.ui.test_plugin_web_model import FakeHost
from untitled3000.core.plugin_manifest import parse_manifest
from untitled3000.ui.plugins.contributions import PluginContributions


def _record(name: str, state: str, contributes: dict[str, Any]) -> Any:
    manifest = parse_manifest(
        {"name": name, "version": "1.0.0", "entry": "m:f", "contributes": contributes}
    )
    return SimpleNamespace(
        name=name, manifest=manifest, contributed=state != "disabled", state=state
    )


def _host(*records: Any) -> Any:
    host: Any = SimpleNamespace(records={r.name: r for r in records}, activated=[])
    host.contributions = PluginContributions(host)
    host.activate = lambda name, reason: host.activated.append((name, reason)) or True
    return host


SQL = {
    "panes": [{"id": "results", "title": "Results"}],
    "tree_views": [{"id": "databases", "title": "Databases"}],
    "menus": {"tree/sql.databases": [{"command": "sql.new_query"}]},
}


def test_declared_tree_views_are_in_the_view_menu() -> None:
    host = _host(_record("sql", "inactive", SQL), _record("off", "disabled", SQL))
    entries = host.contributions.menu_contributions()
    assert [(e.command, dict(e.args), e.caption) for e in entries] == [
        ("plugins.toggle_pane", {"pane": "sql.results"}, "Results"),
        ("plugins.toggle_pane", {"pane": "sql.databases"}, "Databases"),
    ]


def test_a_layout_that_shows_a_declared_tree_view_starts_its_plugin() -> None:
    host = _host(_record("sql", "inactive", SQL))
    frame = SimpleNamespace(
        panes=SimpleNamespace(absent_shown=lambda name: name == "plugin.sql.databases")
    )
    host.contributions.restore_declared_panes(frame)  # type: ignore[arg-type]
    assert host.activated == [("sql", "on_pane:sql.databases")]


def test_context_menu_entries_of_every_plugin() -> None:
    extra = {"menus": {"tree/sql.databases": [{"command": "git.blame", "group": "x"}]}}
    host = _host(
        _record("sql", "active", SQL),
        _record("helper", "inactive", extra),
        _record("off", "disabled", extra),
    )
    entries = host.contributions.tree_menu("sql.databases")
    assert [e.command for e in entries] == ["sql.new_query", "git.blame"]
    assert host.contributions.tree_menu("sql.other") == []


def test_toggle_pane_starts_the_plugin_of_a_tree_view() -> None:
    host = FakeHost()
    toggled: list[Any] = []
    frame: Any = SimpleNamespace()

    def activate() -> None:  # the plugin makes its view in activate
        view: Any = SimpleNamespace(title="Databases", toggle=toggled.append)
        host.ui.trees.views["sql.databases"] = view

    host.on_activate = activate
    assert host.ui.toggle_pane(frame, "sql.databases")
    assert host.activated == ["sql"] and toggled == [frame]
    assert host.ui.has_tree_view("sql.databases")
    assert ("sql.databases", "Databases") in host.ui.pane_titles()
    host.on_activate = None
    assert not host.ui.toggle_pane(frame, "nope.x")


def test_tree_states_per_window() -> None:
    host = FakeHost()
    ui = host.ui
    a: Any = SimpleNamespace()
    b: Any = SimpleNamespace()
    ui.restore_tree_session(a, {"sql.databases": {"expanded": ["db1"]}, "bad": 3, 4: {}})
    ui.restore_tree_session(b, "junk")
    assert ui.tree_session(a) == {"sql.databases": {"expanded": ["db1"]}}
    assert ui.tree_session(b) == {}
    assert ui.tree_state(a, "sql.databases").expanded == {"db1"}
    assert ui.tree_state(b, "sql.databases").expanded == set()
    ui.keep_tree_state(b, "sql.databases", {"selected": "db2"})
    assert ui.tree_state(b, "sql.databases").selected == "db2"
    ui._forget_window(a)
    assert ui.tree_session(a) == {}
