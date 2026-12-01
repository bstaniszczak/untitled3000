"""``ctx.settings.set`` / ``unset`` (Plugin API 1.3.0) in the real editor, through the
built-in ``line_tools`` plugin's ``ctx``: the user settings file and the project's
``project.json`` edited in place, the value visible when the ``Pending`` is done, the
checks made at once, a broken file left alone. Without windows:
``tests/services/test_settings_writer.py``; the rules: ``tests/vectors/plugin_host``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000 import api
from untitled3000.core import jsonc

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


# == settings ===================================================================================
def test_set_writes_the_user_file_keeping_it_and_the_value_takes_effect(u3k: Any, rt: Any) -> None:
    app = u3k.app
    user = app.paths.user_settings
    user.write_text('// mine\n{\n  "editor.tab_size": 3, // keep\n}\n', encoding="utf-8")
    app.load_settings()
    events: list[api.Event] = []
    rt.events.on("settings_changed", events.append)
    long = [{"name": f"conn-{i}", "host": "db.example.com"} for i in range(3)]
    pending = rt.settings.set(f"{PLUGIN}.connections", long)
    assert isinstance(pending, api.Pending) and not pending.done  # written in the background
    assert _done(pending) is None
    text = user.read_text(encoding="utf-8")
    assert text.startswith('// mine\n{\n  "editor.tab_size": 3, // keep\n')
    assert jsonc.loads(text)[PLUGIN]["connections"] == long
    assert rt.settings.get_own("connections") == long  # visible when the Pending is done
    assert app.settings.get("editor.tab_size") == 3
    assert pump(lambda: any(f"{PLUGIN}.connections" in e.keys for e in events))
    # again (a short key, as get_own takes it): replaced in place; then unset
    assert _done(rt.settings.set("connections", [])) is None
    assert rt.settings.get_own("connections") == []
    assert _done(rt.settings.unset(f"{PLUGIN}.connections")) is None
    assert rt.settings.get_own("connections", "gone") == "gone"
    assert jsonc.loads(user.read_text(encoding="utf-8")) == {"editor.tab_size": 3, PLUGIN: {}}


def test_set_checks_at_once(u3k: Any, rt: Any) -> None:
    user = u3k.app.paths.user_settings
    before = user.read_bytes() if user.exists() else None
    with pytest.raises(ValueError, match="own settings"):
        rt.settings.set("editor.font_size", 20)
    with pytest.raises(ValueError, match="own settings"):
        rt.settings.set("vim.mode", "x")
    with pytest.raises(ValueError):
        rt.settings.set(f"{PLUGIN}.a b", 1)
    with pytest.raises(TypeError):
        rt.settings.set(f"{PLUGIN}.x", {1, 2})
    with pytest.raises(ValueError, match="scope"):
        rt.settings.set(f"{PLUGIN}.x", 1, scope="global")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="no project"):
        rt.settings.set(f"{PLUGIN}.x", 1, scope="project")
    assert (user.read_bytes() if user.exists() else None) == before


def test_set_fails_on_a_broken_file_and_leaves_it(u3k: Any, rt: Any) -> None:
    user = u3k.app.paths.user_settings
    user.write_text('{\n  "editor.tab_size": \n}\n', encoding="utf-8")
    pending = rt.settings.set(f"{PLUGIN}.x", 1)
    errors: list[BaseException] = []
    pending.then(lambda _r: None, errors.append)
    assert pump(lambda: bool(errors), timeout=10)
    assert isinstance(errors[0], jsonc.JsoncError)
    with pytest.raises(jsonc.JsoncError):
        pending.result()
    assert user.read_text(encoding="utf-8") == '{\n  "editor.tab_size": \n}\n'


def test_set_with_project_scope_writes_project_json(u3k: Any, rt: Any, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    config = root / ".untitled" / "project.json"
    config.write_text('{\n    "exclude": ["build"] // generated\n}\n', encoding="utf-8")
    u3k.open_folder(root)
    wait_project(u3k)
    assert _done(rt.settings.set(f"{PLUGIN}.last", "prod", scope="project")) is None
    text = config.read_text(encoding="utf-8")
    assert '"exclude": ["build"]' in text and "// generated" in text
    assert jsonc.loads(text)["settings"] == {PLUGIN: {"last": "prod"}}
    assert rt.settings.get_own("last") == "prod"
    assert _done(rt.settings.unset(f"{PLUGIN}.last", scope="project")) is None
    assert rt.settings.get_own("last") is None
    assert jsonc.loads(config.read_text(encoding="utf-8"))["settings"] == {PLUGIN: {}}


# == inspect ====================================================================================
def test_inspect_gives_each_layer_and_tells_null_from_missing(
    u3k: Any, rt: Any, tmp_path: Path
) -> None:
    app = u3k.app
    got = rt.settings.inspect("case_sensitive")  # the manifest's default only
    assert got == api.SettingLayers(
        f"{PLUGIN}.case_sensitive", value=True, default=True, has_default=True
    )
    assert got.source == "default"
    missing = rt.settings.inspect(f"{PLUGIN}.connections")
    assert (missing.value, missing.source, missing.has_user) == (None, None, False)

    app.paths.user_settings.write_text(
        f'{{"{PLUGIN}.connections": [{{"name": "a"}}], "{PLUGIN}": {{"case_sensitive": null}}}}',
        encoding="utf-8",
    )
    app.load_settings()
    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    u3k.open_folder(root)
    wait_project(u3k)
    assert _done(rt.settings.set("connections", [{"name": "b"}], scope="project")) is None
    conns = rt.settings.inspect("connections")
    assert (conns.user, conns.project, conns.value) == (
        [{"name": "a"}],
        [{"name": "b"}],
        [{"name": "b"}],
    )
    assert (conns.has_default, conns.has_user, conns.has_project) == (False, True, True)
    assert conns.source == "project"
    # write back the user file's list, changed: the project's stays as it is
    assert _done(rt.settings.set("connections", [*conns.user, {"name": "c"}])) is None
    again = rt.settings.inspect("connections")
    assert again.user == [{"name": "a"}, {"name": "c"}] and again.project == [{"name": "b"}]
    # null in the user file is set (to None), not missing
    case = rt.settings.inspect(f"{PLUGIN}.case_sensitive")
    assert (case.user, case.has_user, case.default, case.value) == (None, True, True, None)
    # copies
    again.user.append({"name": "x"})
    assert rt.settings.inspect("connections").user == [{"name": "a"}, {"name": "c"}]


def test_inspect_reads_only_own_keys(rt: Any) -> None:
    with pytest.raises(ValueError, match="own settings"):
        rt.settings.inspect("editor.font_size")
    with pytest.raises(TypeError):
        rt.settings.inspect(3)
