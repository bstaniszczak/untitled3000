"""``ctx.settings.schema()`` (Plugin API 1.6.0) without windows: the API surface and the
host's list (the editor's settings, then the contributing plugins' by name, as copies).
The rules themselves: ``tests/core/test_settings_schema.py``."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.core.paths import package_data_dir
from untitled3000.core.plugin_manifest import parse_manifest


def test_api_declares_the_schema() -> None:
    assert tuple(map(int, api.VERSION.split("."))) >= (1, 6, 0)
    assert "schema" in api.Settings.__abstractmethods__
    fields = [f.name for f in dataclasses.fields(api.SettingInfo)]
    assert fields == [
        "key",
        "default",
        "type",
        "description",
        "section",
        "scope",
        "source",
        "docs",
    ]
    info = api.SettingInfo("a.b", 1, "integer", "d", "", "any", "core")
    assert info.docs == {}
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.key = "x"  # type: ignore[misc]
    for name in ("SettingInfo", "SettingType", "SettingInfoScope"):
        assert name in api.__all__


def _manifest(name: str, settings: dict[str, Any]) -> Any:
    return parse_manifest(
        {
            "name": name,
            "version": "1.0.0",
            "entry": "main:activate",
            "contributes": {"settings": settings},
        }
    )


def _rt() -> Any:
    records = {
        "zeta": SimpleNamespace(
            contributed=True,
            manifest=_manifest("zeta", {"list": {"default": [1], "description": "z"}}),
        ),
        "alpha": SimpleNamespace(
            contributed=True,
            manifest=_manifest(
                "alpha", {"prog": {"default": "x", "description": "a", "scope": "machine"}}
            ),
        ),
        "off": SimpleNamespace(
            contributed=False,
            manifest=_manifest("off", {"y": {"default": 1, "description": "disabled"}}),
        ),
    }
    loader = SimpleNamespace(default_file=package_data_dir() / "default_settings.jsonc")
    host = SimpleNamespace(records=records, app=SimpleNamespace(settings_loader=loader))
    return SimpleNamespace(host=host, stopped=False)


def test_schema_lists_the_editor_then_the_plugins_by_name_as_copies() -> None:
    from untitled3000.ui.plugins.host_services import setting_infos

    rt = _rt()
    infos = setting_infos(rt)
    assert all(isinstance(i, api.SettingInfo) for i in infos)
    keys = [i.key for i in infos]
    assert keys[0] == "theme" and "editor.font_size" in keys
    assert keys[-2:] == ["alpha.prog", "zeta.list"]  # by plugin name; disabled ones left out
    assert not any(k.startswith("off.") for k in keys)
    alpha = infos[-2]
    assert (alpha.source, alpha.scope, alpha.type, alpha.description) == (
        "alpha",
        "machine",
        "string",
        "a",
    )
    servers = next(i for i in infos if i.key == "lsp.servers")
    assert servers.type == "object" and servers.scope == "machine"
    assert "basedpyright.command" in servers.docs
    # copies: changing what one call gave changes nothing for the next
    servers.default["basedpyright"]["command"] = ["evil"]
    servers.docs["x"] = "y"  # type: ignore[index]
    infos[-1].default.append(2)
    again = setting_infos(rt)
    servers2 = next(i for i in again if i.key == "lsp.servers")
    assert servers2.default["basedpyright"]["command"] != ["evil"]
    assert "x" not in servers2.docs
    assert again[-1].default == [1]
