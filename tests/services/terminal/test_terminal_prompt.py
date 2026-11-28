"""The "idle at its prompt" heuristic, terminal mode tracking, the paste payload, the key
policy and the theme mapping of the terminal (pure)."""

from __future__ import annotations

import pytest

from untitled3000.core.theme import Theme
from untitled3000.services.terminal.keys import editor_keys, terminal_owns_key
from untitled3000.services.terminal.prompt import (
    PASTE_END,
    PASTE_START,
    IdleTracker,
    ModeTracker,
    ScreenReport,
    paste_payload,
)
from untitled3000.services.terminal.theme import xterm_theme

RULE = "─" * 40
IDLE_SCREEN = ["", "  Welcome", "", RULE, '> Try "write a test"', RULE, "  ? for shortcuts"]
IDLE_SOLID = ["", "  Welcome", "", RULE, ">", RULE, "  ? for shortcuts"]  # placeholder is dim


def report(lines: list[str], solid: list[str] | None = None, seen: int = 1) -> ScreenReport:
    return ScreenReport(tuple(lines), tuple(solid if solid is not None else lines), -1, seen)


def tracker() -> IdleTracker:
    t = IdleTracker(quiet=0.5)
    t.output(10.0)
    t.output_seq = 1
    return t


def test_idle_when_quiet_and_the_prompt_is_empty() -> None:
    t = tracker()
    assert t.state(10.2).reason == "Claude Code is printing output"
    assert t.state(11.0).reason == "waiting for the terminal screen"
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    assert t.state(11.0).idle


def test_busy_marker_prompt_text_and_typing() -> None:
    t = tracker()
    busy = [*IDLE_SCREEN[:3], "✻ Thinking… (3s · esc to interrupt)", *IDLE_SCREEN[3:]]
    t.screen(report(busy, [*IDLE_SOLID[:3], busy[3], *IDLE_SOLID[3:]]))
    assert t.state(11.0).reason == "Claude Code is working"
    typed = [*IDLE_SCREEN[:4], "> fix the bug", *IDLE_SCREEN[5:]]
    t.screen(report(typed))
    assert t.state(11.0).reason == "the prompt already contains text"
    t.screen(report(["$ ls", "a b c", "$"]))
    assert t.state(11.0).reason == "Claude Code is not at its prompt"
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    t.input(10.9)
    assert t.state(11.0).reason == "you are typing in the terminal"
    assert t.state(11.5).idle


def test_reports_older_than_the_output_are_ignored() -> None:
    t = tracker()
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    t.output(12.0)
    t.output_seq = 2
    assert t.state(13.0).reason == "waiting for the terminal screen"
    t.screen(report(IDLE_SCREEN, IDLE_SOLID, seen=1))  # stale: ignored
    assert not t.state(13.0).idle
    t.screen(report(IDLE_SCREEN, IDLE_SOLID, seen=2))
    assert t.state(13.0).idle


@pytest.mark.parametrize(
    "line",
    ["│ > ", "│ >                                 │", "\u276f ", ">", "  >  "],
)
def test_prompt_variants(line: str) -> None:
    t = tracker()
    t.screen(report(["x", line]))
    assert t.state(11.0).idle, line


def test_selection_menus_are_not_a_prompt() -> None:
    t = tracker()
    t.screen(report(["Use the browser?", "\u276f No, keep browser tools off", "  Yes"]))
    assert t.state(11.0).reason == "the prompt already contains text"


def test_bad_patterns_never_raise() -> None:
    t = IdleTracker(quiet=0.1, busy_pattern="(", prompt_pattern="[")
    t.output_seq = 0
    t.screen(report(["> "], seen=0))
    assert t.state(5.0).reason == "Claude Code is not at its prompt"


def test_mode_tracker_follows_bracketed_paste_across_chunks() -> None:
    m = ModeTracker()
    m.feed("hello \x1b[?20")
    assert not m.bracketed_paste
    m.feed("04h world")
    assert m.bracketed_paste
    m.feed("\x1b[?1049;2004l")
    assert not m.bracketed_paste
    m.feed("\x1b[?2004h\x1b[?25l")
    assert m.bracketed_paste


def test_paste_payload() -> None:
    assert paste_payload("explain foo", bracketed=True) == (
        f"{PASTE_START}explain foo{PASTE_END}",
        False,
    )
    data, submit = paste_payload("line 1\r\nline 2\n", bracketed=True)
    assert data == f"{PASTE_START}line 1\rline 2{PASTE_END}" and submit
    # the text can never end the paste early or inject escape sequences
    data, _ = paste_payload(f"evil{PASTE_END}\x1b[2Jrm -rf", bracketed=True)
    assert data.count("\x1b") == 2 and data.endswith(PASTE_END)
    assert paste_payload("plain\n", bracketed=False) == ("plain", True)
    assert paste_payload("\n", bracketed=True) == ("", True)


@pytest.mark.parametrize(
    ("key", "owned"),
    [
        ("a", True),
        ("shift+a", True),
        ("enter", True),
        ("escape", True),
        ("tab", True),
        ("shift+tab", True),
        ("up", True),
        ("ctrl+c", True),
        ("ctrl+d", True),
        ("ctrl+r", True),
        ("ctrl+k", True),
        ("ctrl+[", True),
        ("alt+b", True),
        ("ctrl+left", True),
        ("ctrl+backspace", True),
        ("ctrl+space", True),
        ("pageup", True),
        ("ctrl+shift+p", False),
        ("ctrl+shift+c", False),
        ("ctrl+tab", False),
        ("ctrl+pagedown", False),
        ("f5", False),
        ("shift+f7", False),
        ("ctrl+`", False),
        ("alt+1", False),
        ("ctrl+1", False),
        ("ctrl+alt+p", False),
        ("super+c", False),
    ],
)
def test_terminal_owns_key(key: str, owned: bool) -> None:
    assert terminal_owns_key(key) is owned


def test_editor_keys() -> None:
    keys = editor_keys(["ctrl+shift+p", "ctrl+c", "f5", "ctrl+k", "alt+1"], always=["ctrl+p"])
    assert keys == ["alt+1", "ctrl+p", "ctrl+shift+p", "f5"]


def test_xterm_theme() -> None:
    dark = Theme("D", True, {"background": "#101010", "foreground": "#eeeeee", "caret": "#ff0000"})
    t = xterm_theme(dark)
    assert (t["background"], t["foreground"], t["cursor"]) == ("#101010", "#eeeeee", "#ff0000")
    assert t["red"] == "#cd3131" and t["brightWhite"] == "#e5e5e5"
    light = Theme("L", False, {"terminal_red": "#aa0000"})
    t = xterm_theme(light)
    assert t["red"] == "#aa0000" and t["green"] == "#107c10"
