"""Functions documented as "never raises" survive hostile input (review J-4)."""

from __future__ import annotations

import pytest

from untitled3000.core import docker_packages, webview
from untitled3000.core.globs import compile_glob, glob_match
from untitled3000.core.goto import parse_goto_query
from untitled3000.core.importers import colors


def test_goto_line_with_thousands_of_digits() -> None:
    q = parse_goto_query(":" + "9" * 5000)
    assert q.line is not None and q.line > 10**9
    q = parse_goto_query("a.py:1:" + "9" * 5000)
    assert q.col is not None


def test_bad_character_class_in_a_glob_is_literal() -> None:
    assert compile_glob("[z-a].py").fullmatch("[z-a].py")
    assert glob_match("src/{a,[z-a]}.py", "src/a.py") is False


def test_deeply_nested_json_from_a_page_is_not_json() -> None:
    with pytest.raises(webview.WebMessageError) as e:
        webview.parse_page_message('{"a":' + "[" * 50000 + "]" * 50000 + "}")
    assert e.value.code in {"not_json", "bad_envelope", "too_large"}


def test_deeply_nested_interpreter_facts_are_a_packages_error() -> None:
    text = '{"a":' + "[" * 50000 + "]" * 50000 + "}"
    with pytest.raises(docker_packages.PackagesError):
        docker_packages.parse_facts(text)


def test_colour_function_with_bad_number_is_a_colour_error() -> None:
    with pytest.raises(colors.ColorError):
        colors.ColorParser().parse("hsl(10, abc, 50%)")
