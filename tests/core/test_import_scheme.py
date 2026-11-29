from __future__ import annotations

import json
from typing import Any

import pytest
from tests.import_fixtures import FANCY_OVERRIDE, FANCY_SCHEME, TINY_TMTHEME, USER_SCHEME

from untitled3000.core import jsonc
from untitled3000.core.importers import color_scheme as cs
from untitled3000.core.paths import package_data_dir
from untitled3000.core.theme import parse_theme


@pytest.fixture(scope="module")
def base() -> dict[str, Any]:
    return jsonc.load(package_data_dir() / "themes" / "untitled-dark.jsonc")


def test_parse_color_scheme_accepts_sublime_json() -> None:
    text = '// c\n{ "name": "X", "globals": {"background": "#000",}, "rules": [], }'
    assert cs.parse_color_scheme(text)["globals"] == {"background": "#000"}
    with pytest.raises(cs.SchemeError):
        cs.parse_color_scheme("[]")
    with pytest.raises(cs.SchemeError):
        cs.parse_color_scheme('{"rules": {}}')


def test_parse_tmtheme() -> None:
    s = cs.parse_tmtheme(TINY_TMTHEME.encode())
    assert s["name"] == "Tiny"
    assert s["globals"] == {
        "background": "#000000",
        "foreground": "#FFFFFF",
        "line_highlight": "#FFFFFF20",
        "selection": "#334455",
    }
    assert s["rules"] == [
        {
            "scope": "comment",
            "name": "Comment",
            "foreground": "#888888",
            "font_style": "italic underline",
        }
    ]
    with pytest.raises(cs.SchemeError):
        cs.parse_tmtheme(b"<plist><dict>")
    with pytest.raises(cs.SchemeError):
        cs.parse_tmtheme(b'<?xml version="1.0"?><plist version="1.0"><dict></dict></plist>')


def test_merge_override() -> None:
    merged = cs.merge_override(FANCY_SCHEME, FANCY_OVERRIDE)
    assert merged["globals"]["caret"] == "#ff0000"
    assert merged["globals"]["background"] == "#fafafa"
    assert [r["scope"] for r in merged["rules"]] == ["string", "comment"]
    assert merged["name"] == "Fancy"


def test_convert_user_scheme(base: dict[str, Any]) -> None:
    conv = cs.convert(USER_SCHEME, name="My (Sublime)", base_theme=base)
    t = conv.theme
    assert t["dark"] is True
    ui = t["ui"]
    assert ui["background"] == "#202020"
    assert ui["foreground"] == "#e6e6e6"
    assert ui["caret"] == "#ff8800"
    assert ui["line_highlight"] == "#343434"  # 10 % of the foreground over the background
    assert ui["selection"] == "#585858"
    # every ui key of the base theme is produced, except the optional ones the scheme lacks
    assert set(base["ui"]) - set(ui) == {"selection_foreground"}
    # semantic colours come from the base theme
    assert ui["diagnostic_error"] == base["ui"]["diagnostic_error"]
    sc = t["scopes"]
    assert sc["comment"] == {"fg": "#808080", "italic": True}
    assert sc["string"] == {"fg": "#a0e070"}
    assert sc["docstring"] == {"fg": "#808080", "italic": True}  # comment.block.documentation
    assert sc["keyword"] == {"fg": "#ff6080", "bold": True}
    assert sc["operator"] == {"fg": "#e6e6e6"}  # excluded from the keyword rule
    assert sc["function"] == {"fg": "#60c0ff"}
    assert sc["default"] == {"fg": "#e6e6e6"}
    assert set(cs.SCOPE_TARGETS) | {"default"} == set(sc)
    assert conv.unmapped_globals == ["misspelling"]
    assert "line_highlight" in conv.mapped_globals
    assert conv.warnings == []


def test_convert_light_scheme_derives_chrome(base: dict[str, Any]) -> None:
    conv = cs.convert(FANCY_SCHEME, name="Fancy", base_theme=base)
    ui = conv.theme["ui"]
    assert conv.theme["dark"] is False
    assert ui["palette_match"] == ui["popup_match"] == "#0066cc"  # the accent
    assert ui["chrome_background"] != base["ui"]["chrome_background"]
    assert ui["tab_active_background"] == "#fafafa"


def test_selection_foreground_only_when_the_scheme_sets_it(base: dict[str, Any]) -> None:
    scheme = {
        "globals": {
            "background": "#000000",
            "foreground": "#ffffff",
            "selection_foreground": "#ffcc00",
        },
        "rules": [],
    }
    conv = cs.convert(scheme, name="S", base_theme=base)
    assert conv.theme["ui"]["selection_foreground"] == "#ffcc00"
    assert "selection_foreground" in conv.mapped_globals
    del scheme["globals"]["selection_foreground"]
    # absent: selected text keeps its syntax colours (no neutral grey made up for it)
    assert "selection_foreground" not in cs.convert(scheme, name="S", base_theme=base).theme["ui"]


def test_rule_priority_per_property(base: dict[str, Any]) -> None:
    scheme = {
        "globals": {"background": "#000000", "foreground": "#ffffff"},
        "rules": [
            {"scope": "string", "foreground": "#111111", "font_style": "italic"},
            {"scope": "string.quoted", "foreground": "#222222"},
            {"scope": "string", "foreground": "#333333"},  # later, but less specific than quoted
            {"scope": "source string", "background": "#440000"},
            {"scope": "invalid", "foreground": ["#ff0000", "#00ff00"]},  # gradient: first colour
            {"scope": "comment", "foreground": "bogus"},
        ],
    }
    conv = cs.convert(scheme, name="P", base_theme=base)
    assert conv.theme["scopes"]["string"] == {"fg": "#222222", "bg": "#440000", "italic": True}
    assert conv.theme["scopes"]["invalid"]["fg"] == "#ff0000"
    assert conv.theme["scopes"]["comment"]["fg"] == "#ffffff"
    assert any("comment foreground" in w for w in conv.warnings)


def test_bad_selector_is_a_warning(base: dict[str, Any]) -> None:
    scheme = {
        "globals": {"background": "#000", "foreground": "#fff"},
        "rules": [{"name": "Broken", "scope": "(string", "foreground": "#f00"}],
    }
    conv = cs.convert(scheme, name="B", base_theme=base)
    assert any("Broken" in w for w in conv.warnings)


def test_unreadable_background_is_an_error(base: dict[str, Any]) -> None:
    with pytest.raises(cs.SchemeError):
        cs.convert({"globals": {"background": "nope"}}, name="x", base_theme=base)


def test_render_theme_is_a_valid_theme(base: dict[str, Any]) -> None:
    conv = cs.convert(cs.parse_tmtheme(TINY_TMTHEME.encode()), name='Tiny "T"', base_theme=base)
    text = cs.render_theme(conv.theme, origin="C:\\x.sublime-package > Tiny.tmTheme")
    theme = parse_theme(jsonc.loads(text))
    assert theme.name == 'Tiny "T"'
    assert theme.ui["line_highlight"] == "#202020"
    assert theme.scope("comment").italic and theme.scope("comment").underline
    assert "Tiny.tmTheme" in text.splitlines()[2]
    assert json.loads(jsonc.strip_jsonc(text))["dark"] is True


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Mariana", "sublime-mariana"),
        ("Solarized (Light)", "sublime-solarized-light"),
        ("Slush & Poppies", "sublime-slush-poppies"),
        ("???", "sublime-scheme"),
    ],
)
def test_theme_slug(name: str, slug: str) -> None:
    assert cs.theme_slug(name) == slug
