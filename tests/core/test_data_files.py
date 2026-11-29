"""Shipped data files must parse (settings, keymap, menu)."""

from __future__ import annotations

import json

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


def _duplicate_keys(text: str) -> list[str]:
    """Every key that occurs twice in one object (at any depth): plain ``json.loads`` lets
    the later one silently replace the earlier one."""
    found: list[str] = []

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        seen: set[str] = set()
        for key, _value in items:
            if key in seen:
                found.append(key)
            seen.add(key)
        return dict(items)

    json.loads(jsonc.strip_jsonc(text), object_pairs_hook=pairs)
    return found


def _shipped_json_files() -> list[str]:
    return sorted(
        p.relative_to(DATA).as_posix()
        for p in DATA.rglob("*")
        if p.is_file() and p.suffix in (".json", ".jsonc")
    )


def test_duplicate_keys_are_found() -> None:
    assert _duplicate_keys('{"a": 1, "b": {"x": 1, "x": 2}, "a": 3}') == ["x", "a"]
    assert _duplicate_keys('[{"a": 1}, {"a": 2}] // two objects') == []


def test_no_duplicate_keys_in_shipped_data_files() -> None:
    files = _shipped_json_files()
    assert {"default_settings.jsonc", "default_keymap.jsonc", "default_menu.jsonc"} <= set(files)
    assert any(f.startswith("themes/") for f in files)
    for name in files:
        dupes = _duplicate_keys((DATA / name).read_text(encoding="utf-8-sig"))
        assert not dupes, f"{name}: duplicate keys {dupes} (the later one would win silently)"
