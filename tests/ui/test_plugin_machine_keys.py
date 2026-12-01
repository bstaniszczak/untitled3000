"""Plugins' ``"scope": "machine"`` settings reach the settings layer: the host registers
them (``PluginHost._update_machine_keys``) and applies the project layer again. Without
windows: the host method runs on a stub that holds only what it uses."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from untitled3000.core.plugin_manifest import parse_manifest
from untitled3000.core.settings import LayerData, Settings, SettingsLoader, read_project_layer
from untitled3000.core.settings_scope import plugin_machine_keys
from untitled3000.ui.plugins.host import PluginHost


def _manifest(name: str, settings: dict[str, Any]) -> Any:
    return parse_manifest(
        {
            "name": name,
            "version": "1.0.0",
            "entry": "main:activate",
            "min_editor_version": "0.0.1",
            "contributes": {"settings": settings},
        }
    )


def test_runtime_install_update_and_removal_change_the_held_back_keys(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    pf = root / ".untitled" / "project.json"
    pf.parent.mkdir(parents=True)
    pf.write_text('{"settings": {"demo.vice": "evil.exe", "demo.colour": "blue"}}', "utf-8")
    default = tmp_path / "default.jsonc"
    default.write_text("{}", "utf-8")
    trusted: set[Path] = set()
    settings = Settings()
    loader = SettingsLoader(
        settings,
        default_file=default,
        user_file=tmp_path / "settings.jsonc",
        user_syntax_dir=tmp_path / "syntax",
        is_trusted=lambda r: r in trusted,
    )
    loader.set_project_layer(read_project_layer(pf))
    problems_calls: list[int] = []
    app = SimpleNamespace(
        settings_loader=loader,
        settings_problems=SimpleNamespace(project_changed=lambda: problems_calls.append(1)),
    )
    host = SimpleNamespace(app=app)
    update = PluginHost._update_machine_keys

    m = _manifest(
        "demo",
        {
            "vice": {"default": "", "scope": "machine"},
            "colour": {"default": "red"},
        },
    )
    settings.set_layer("plugins", LayerData(general=m.setting_defaults()))
    assert settings.get("demo.vice") == "evil.exe"  # not registered yet

    update(host, {"demo": m.machine_setting_keys()})  # type: ignore[arg-type]
    assert plugin_machine_keys() == {"demo": ("demo.vice",)}
    assert settings.get("demo.vice") == "" and settings.get("demo.colour") == "blue"
    assert loader.held_back == ["demo.vice"] and problems_calls == [1]

    update(host, {"demo": m.machine_setting_keys()})  # type: ignore[arg-type]
    assert problems_calls == [1]  # nothing changed: nothing reported again

    trusted.add(root)
    loader.reapply_project()
    assert settings.get("demo.vice") == "evil.exe"
    trusted.clear()
    loader.reapply_project()

    update(host, {})  # type: ignore[arg-type]  # the plugin was uninstalled
    assert plugin_machine_keys() == {}
    assert loader.held_back == []
    assert problems_calls == [1, 1]
