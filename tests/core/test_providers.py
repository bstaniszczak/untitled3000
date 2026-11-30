"""``core/providers.py``: what the vectors (``tests/vectors/providers``) cannot state."""

from __future__ import annotations

import pytest

from untitled3000.core.providers import (
    HoverPart,
    Selector,
    Target,
    check_timeout,
    make_selector,
    merge_hovers,
    merge_targets,
    selector_matches,
)


def test_make_selector_keeps_tuples() -> None:
    assert make_selector(("python",), ["*.py"]) == Selector(("python",), ("*.py",))
    assert make_selector() == Selector(None, None)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "1", None, True, 0])
def test_check_timeout_refuses(value: object) -> None:
    with pytest.raises(ValueError):
        check_timeout(value)


def test_payload_survives_the_merge_and_is_not_compared() -> None:
    a = Target("/p/a.py", 1, payload=("lsp", 1))
    b = Target("/p/a.py", 1, title="t", plugin="x", payload=("plugin", 2))
    merged = merge_targets([a], [b])
    assert merged == [Target("/p/a.py", 1, title="t")]
    assert merged[0].payload == ("lsp", 1)


def test_root_with_trailing_separator() -> None:
    sel = make_selector(globs=["templates/*.html"])
    assert selector_matches(sel, syntax="html", path="/p/templates/a.html", root="/p/")
    assert not selector_matches(sel, syntax="html", path="/p/templates/a.html", root="/")


def test_single_source_is_never_labelled() -> None:
    assert merge_hovers("", [HoverPart("p", "x", "Pretty")]) == "x"
