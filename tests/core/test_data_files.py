"""Shipped data files must parse (settings, keymap, menu)."""

from __future__ import annotations

from untitled3000.core import jsonc
from untitled3000.core.keymap import parse_bindings
from untitled3000.core.paths import package_data_dir
from untitled3000.core.settings import Settings, parse_settings_object

DATA = package_data_dir()


def test_default_settings_parse() -> None:
    data = parse_settings_object(jsonc.load(DATA / "default_settings.jsonc"))
    s = Settings()
    s.set_layer("default", data)
    assert s.get("editor.tab_size") == 4
    assert s.get("editor.tab_size", syntax="json") == 2
    assert s.get("files.associations") == {}


def test_default_keymap_parses() -> None:
    bindings = parse_bindings(jsonc.load(DATA / "default_keymap.jsonc"), source="default")
    assert any(b.command == "palette.show_commands" for b in bindings)


def test_default_menu_shape() -> None:
    menu = jsonc.load(DATA / "default_menu.jsonc")
    assert isinstance(menu, list)
    for top in menu:
        assert "caption" in top
        for item in top["children"]:
            assert item == "-" or "command" in item
