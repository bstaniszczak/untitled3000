from __future__ import annotations

import pytest

from untitled3000.core.when import WhenError, compile_when, evaluate

CTX = {
    "editor_focus": True,
    "sidebar_focus": False,
    "syntax": "python",
    "selections": 2,
    "panel": None,
}


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("", True),
        ("editor_focus", True),
        ("sidebar_focus", False),
        ("missing_key", False),
        ("!sidebar_focus", True),
        ("!!editor_focus", True),
        ("editor_focus && !sidebar_focus", True),
        ("sidebar_focus || editor_focus", True),
        ("sidebar_focus || missing", False),
        ("syntax == 'python'", True),
        ('syntax == "markdown"', False),
        ("syntax != 'markdown'", True),
        ("selections == 2", True),
        ("selections != 1 && editor_focus", True),
        ("!(editor_focus && syntax == 'python')", False),
        ("(sidebar_focus || editor_focus) && syntax == 'python'", True),
        ("panel == 'find'", False),
        ("true", True),
        ("false || editor_focus", True),
        ("a.b.c", False),
    ],
)
def test_evaluate(src: str, expected: bool) -> None:
    assert evaluate(src, CTX) is expected


def test_none_clause_is_true() -> None:
    assert evaluate(None, {}) is True


@pytest.mark.parametrize("src", ["&&", "a &&", "(a", "a)", "a == ", "a == b", "a $ b", "a b"])
def test_syntax_errors(src: str) -> None:
    with pytest.raises(WhenError):
        compile_when(src)


def test_compiled_is_cached() -> None:
    assert compile_when("editor_focus") is compile_when("editor_focus")
