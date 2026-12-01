"""core/previews.py: preview state, transitions, the session field (vectors: previews/*)."""

from __future__ import annotations

import pytest

from untitled3000.core import previews as P
from untitled3000.core.previews import PreviewState


def test_session_field_round_trips() -> None:
    state = PreviewState("demo.cad", "split", "preview", 0.3, True, {"zoom": [1, 2]})
    raw = P.state_to_json(state)
    assert raw is not None
    assert P.parse_state(raw) == state


def test_default_state_is_not_saved() -> None:
    assert P.state_to_json(PreviewState()) is None
    assert P.parse_state(P.state_to_json(PreviewState())) is None


def test_page_state_too_big_or_not_json_is_dropped() -> None:
    big = {"provider": "x.y", "state": "a" * (P.MAX_STATE_BYTES + 1)}
    parsed = P.parse_state(big)
    assert parsed is not None and parsed.state is None and parsed.provider == "x.y"
    nan = P.parse_state({"provider": "x.y", "state": [float("nan")]})
    assert nan is not None and nan.state is None


@pytest.mark.parametrize("mode", P.MODES)
@pytest.mark.parametrize("default", P.LAYOUTS)
def test_every_state_shows_the_editor_or_the_preview(mode: P.Mode, default: P.Layout) -> None:
    for layout in (None, *P.LAYOUTS):
        for shown in P.SHOWN:
            for collapsed in (False, True):
                s = PreviewState(layout=layout, shown=shown, collapsed=collapsed)
                assert any(P.parts(s, mode, default))
                for step in (P.toggle_preview, P.toggle_panel):
                    assert any(P.parts(step(s, mode, default), mode, default))


def test_toggle_preview_twice_from_tabs_comes_back() -> None:
    s = PreviewState(layout="tabs")
    assert P.toggle_preview(P.toggle_preview(s, "toggle"), "toggle") == s
    a = PreviewState(collapsed=False)
    assert P.toggle_panel(P.toggle_panel(a, "always"), "always") == a


def test_sash_survives_a_resize() -> None:
    ratio = P.sash_ratio(250, 1000)
    assert ratio == 0.25
    assert P.sash_position(ratio, 2000) == 500


def test_argument_errors_name_the_argument() -> None:
    with pytest.raises(TypeError, match="debounce_ms"):
        P.check_debounce("300")
    with pytest.raises(ValueError, match="placement"):
        P.check_placement("left")
    with pytest.raises(ValueError, match="mode"):
        P.check_mode("sometimes")


# -- API 1.3.0 ----------------------------------------------------------------------------------
def test_hide_after_show_shows_the_editor_alone() -> None:
    for mode in P.MODES:
        for default in P.LAYOUTS:
            for layout in (None, *P.LAYOUTS):
                s = P.show(PreviewState(layout=layout), "preview", mode=mode)
                editor, preview = P.parts(P.hide(s, mode, default), mode, default)
                assert editor and not preview


def test_layout_info_matches_parts() -> None:
    s = PreviewState(layout="split")
    info = P.layout_info(s, "toggle")
    assert (info["editor_visible"], info["preview_visible"]) == P.parts(s, "toggle")
    only = P.layout_info(s, "toggle", only=True)
    assert (only["editor_visible"], only["preview_visible"]) == P.only_parts()


def test_content_condition_errors_name_the_argument() -> None:
    with pytest.raises(TypeError, match="content"):
        P.check_content(b"cadquery")
    with pytest.raises(ValueError, match="regular expression"):
        P.check_content("[")
    pattern = P.check_content(r"^import\s+cadquery")
    assert pattern is not None and P.content_matches(pattern, "x\nimport cadquery\n")
