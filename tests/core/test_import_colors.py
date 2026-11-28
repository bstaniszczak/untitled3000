from __future__ import annotations

import pytest

from untitled3000.core.importers import selector
from untitled3000.core.importers.colors import BLACK, WHITE, Color, ColorError, ColorParser, mix


def hexof(value: str, variables: dict[str, str] | None = None, over: Color = BLACK) -> str:
    return ColorParser(variables).hex(value, over)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#abc", "#aabbcc"),
        ("#AABBCC", "#aabbcc"),
        ("#ffffff80", "#808080"),  # 50 % white over black
        ("#fff8", "#888888"),
        ("rgb(255, 0, 0)", "#ff0000"),
        ("rgb(100% 0% 0%)", "#ff0000"),
        ("rgba(255, 255, 255, 0.5)", "#808080"),
        ("rgb(255 255 255 / 50%)", "#808080"),
        ("hsl(0, 100%, 50%)", "#ff0000"),
        ("hsl(120deg, 100%, 25%)", "#008000"),
        ("hsla(240, 100%, 50%, 1)", "#0000ff"),
        ("white", "#ffffff"),
        ("Orange", "#ffa500"),
        ("transparent", "#000000"),
    ],
)
def test_colour_formats(value: str, expected: str) -> None:
    assert hexof(value) == expected


def test_variables_and_nested_variables() -> None:
    v = {"a": "#102030", "b": "var(a)", "c": "var(--b)"}
    assert hexof("var(c)", v) == "#102030"


def test_variable_loop_and_unknown_variable() -> None:
    with pytest.raises(ColorError, match="loop"):
        ColorParser({"a": "var(b)", "b": "var(a)"}).parse("var(a)")
    with pytest.raises(ColorError, match="unknown variable"):
        ColorParser().parse("var(nope)")


@pytest.mark.parametrize(
    "bad", ["#12", "#ggg", "rgb(1, 2)", "nonsense", "lab(1 2 3)", "hsl(x, 1, 1)"]
)
def test_bad_colours(bad: str) -> None:
    with pytest.raises(ColorError):
        ColorParser().parse(bad)


def test_color_mod_alpha_blend_lightness() -> None:
    p = ColorParser({"fg": "#ffffff", "bg": "#000000"})
    assert p.hex("color(var(fg) alpha(0.25))", BLACK) == "#404040"
    assert p.hex("color(var(fg) a(25%))", BLACK) == "#404040"
    # blend keeps this much of the base colour
    assert p.hex("color(var(fg) blend(var(bg) 75%))", BLACK) == "#bfbfbf"
    assert p.hex("color(#ff0000 blend(#0000ff 50%))", BLACK) == "#800080"
    # blenda mixes alpha too
    assert p.parse("color(#ffffff blenda(#00000000 50%))").a == pytest.approx(0.5)
    assert p.hex("color(hsl(0, 0%, 50%) lightness(+10%))", BLACK) == "#999999"
    assert p.hex("color(hsl(0, 0%, 50%) l(- 10%))", BLACK) == "#666666"
    assert p.hex("color(hsl(0, 0%, 50%) lightness(*0.5))", BLACK) == "#404040"
    assert p.hex("color(hsl(0, 100%, 50%) saturation(0%))", BLACK) == "#808080"
    assert p.warnings == []


def test_color_mod_unknown_adjuster_is_a_warning() -> None:
    p = ColorParser()
    assert p.hex("color(#123456 min-contrast(#000 4.5) wobble(3))", BLACK) == "#123456"
    assert any("min-contrast" in w for w in p.warnings)
    assert any("wobble" in w for w in p.warnings)


def test_alpha_is_flattened_over_the_given_background() -> None:
    assert hexof("#00000080", over=WHITE) == "#7f7f7f"


def test_mix_and_luminance() -> None:
    assert mix(WHITE, BLACK, 0.25).hex() == "#404040"
    assert WHITE.luminance() == pytest.approx(1.0)
    assert BLACK.luminance() == 0.0


# -- selectors ---------------------------------------------------------------------------------
PY_STRING = "source.python meta.string.python string.quoted.double.python"


@pytest.mark.parametrize(
    ("sel", "scope", "matches"),
    [
        ("string", PY_STRING, True),
        ("string.quoted", PY_STRING, True),
        ("string.quoted.single", PY_STRING, False),
        ("str", PY_STRING, False),  # parts, not characters
        ("source string", PY_STRING, True),
        ("string source", PY_STRING, False),  # order matters
        ("comment, string", PY_STRING, True),
        ("comment | string", PY_STRING, True),
        ("string - meta.string", PY_STRING, False),
        ("string - comment", PY_STRING, True),
        ("string & source.python", PY_STRING, True),
        ("string & source.js", PY_STRING, False),
        ("keyword - (keyword.operator | keyword.other)", "source.c keyword.control.c", True),
        ("keyword - (keyword.operator || keyword.other)", "source.c keyword.operator.c", False),
        ("entity.other.inherited-class", "source.python entity.other.inherited-class.python", True),
        ("", PY_STRING, False),
        (", string,", PY_STRING, True),
    ],
)
def test_selector_matching(sel: str, scope: str, matches: bool) -> None:
    assert (selector.score(sel, scope) is not None) is matches


def _score(sel: str) -> selector.Score:
    s = selector.score(sel, PY_STRING)
    assert s is not None
    return s


def test_selector_scores_prefer_deeper_and_longer_matches() -> None:
    assert _score("string") > _score("meta.string")
    assert _score("string.quoted") > _score("string")
    assert _score("source string") > _score("string")
    assert _score("string") > _score("source")


@pytest.mark.parametrize("bad", ["(string", "string )", "- -", "a ( b"])
def test_selector_errors(bad: str) -> None:
    with pytest.raises(selector.SelectorError):
        selector.score(bad, PY_STRING)
