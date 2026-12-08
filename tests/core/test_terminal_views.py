"""The views of a terminal's tab: which one a tab shows and the bottom tabs' labels."""

from __future__ import annotations

from untitled3000.core.terminal_views import ATTENTION, CONSOLE, shown_key, tab_labels

VIEWS = [("agent_changes", "Agent changes (3)")]


def test_a_tab_shows_the_wanted_view_only_when_the_terminal_has_it() -> None:
    assert shown_key("agent_changes", ["agent_changes"]) == "agent_changes"
    assert shown_key("agent_changes", []) == CONSOLE  # a plain shell has no such view
    assert shown_key(None, ["agent_changes"]) == CONSOLE
    assert shown_key(CONSOLE, ["agent_changes"]) == CONSOLE


def test_no_views_no_tabs() -> None:
    assert tab_labels([], CONSOLE) == []
    assert tab_labels([], CONSOLE, attention=True) == []


def test_console_comes_first_then_the_views() -> None:
    assert tab_labels(VIEWS, CONSOLE) == [(CONSOLE, "Console"), *VIEWS]
    assert tab_labels(VIEWS, "agent_changes") == [(CONSOLE, "Console"), *VIEWS]


def test_the_dot_marks_a_covered_console_only() -> None:
    covered = tab_labels(VIEWS, "agent_changes", attention=True)
    assert covered[0] == (CONSOLE, f"Console {ATTENTION}") and covered[1:] == VIEWS
    # the console is in view: the user sees what it wants
    assert tab_labels(VIEWS, CONSOLE, attention=True)[0] == (CONSOLE, "Console")
