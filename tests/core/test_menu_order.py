"""Top-level menu order: Preferences second to last, Help last, whatever is added."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000.core import jsonc
from untitled3000.core.plugin_manifest import MenuContribution, merge_menu, order_menus

DATA = Path(__file__).resolve().parents[2] / "src" / "untitled3000" / "data"


def captions(spec: list[Any]) -> list[str]:
    return [str(t["caption"]).replace("&", "") for t in spec]


def default_spec() -> list[Any]:
    return jsonc.load(DATA / "default_menu.jsonc")


def test_default_menu_ends_with_preferences_and_help() -> None:
    assert captions(order_menus(default_spec()))[-2:] == ["Preferences", "Help"]


def test_new_menus_go_before_preferences() -> None:
    spec = default_spec()
    for name in ("Terminal", "Docker", "Claude"):
        spec = merge_menu(spec, [MenuContribution(name, f"{name.lower()}.go")])
    out = captions(order_menus(spec))
    assert out[-5:] == ["Terminal", "Docker", "Claude", "Preferences", "Help"]


def test_order_menus_moves_misplaced_tail_menus() -> None:
    spec = [
        {"caption": "&Help", "children": []},
        {"caption": "&File", "children": []},
        {"caption": "&Preferences", "children": []},
        {"caption": "Debug", "children": []},
    ]
    assert captions(order_menus(spec)) == ["File", "Debug", "Preferences", "Help"]
    assert captions(spec) == ["Help", "File", "Preferences", "Debug"]  # not modified


def test_order_menus_without_tail_menus() -> None:
    spec = [{"caption": "A"}, {"caption": "B"}]
    assert captions(order_menus(spec)) == ["A", "B"]
    only_help = [{"caption": "Help"}, {"caption": "A"}]
    assert captions(order_menus(only_help)) == ["A", "Help"]
    assert captions(merge_menu(only_help, [MenuContribution("New", "x.y")])) == [
        "New",
        "Help",
        "A",
    ]  # before the first tail menu; order_menus fixes the rest


def test_contributions_to_existing_tail_menus_stay_in_place() -> None:
    spec = merge_menu(default_spec(), [MenuContribution("Preferences", "demo.prefs")])
    out = order_menus(spec)
    assert captions(out)[-2:] == ["Preferences", "Help"]
    assert out[-2]["children"][-1] == {"command": "demo.prefs"}
