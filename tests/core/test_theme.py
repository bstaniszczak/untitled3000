from __future__ import annotations

import pytest

from untitled3000.core.paths import package_data_dir
from untitled3000.core.theme import ThemeError, find_theme, load_theme, parse_theme


def test_default_theme_loads() -> None:
    path = find_theme("untitled-dark", [package_data_dir() / "themes"])
    assert path is not None
    t = load_theme(path)
    assert t.dark
    assert t.color("background").startswith("#")
    assert t.scope("comment").italic


def test_scope_fallback_to_parent_and_default() -> None:
    t = parse_theme({"scopes": {"default": {"fg": "#111111"}, "string": {"fg": "#222222"}}})
    assert t.scope("string.doc.python").fg == "#222222"
    assert t.scope("nothing").fg == "#111111"


@pytest.mark.parametrize(
    "bad",
    [[], {"ui": {"background": "red"}}, {"scopes": {"x": "red"}}, {"scopes": {"x": {"fg": "#12"}}}],
)
def test_invalid_themes(bad: object) -> None:
    with pytest.raises(ThemeError):
        parse_theme(bad)


def test_missing_ui_colour_with_fallback() -> None:
    t = parse_theme({"ui": {}})
    assert t.color("x", "#000000") == "#000000"
    with pytest.raises(KeyError):
        t.color("x")
