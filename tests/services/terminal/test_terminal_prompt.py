"""The "idle at its prompt" heuristic, terminal mode tracking, the paste payload, the key
policy and the theme mapping of the terminal (pure)."""

from __future__ import annotations

import pytest

from untitled3000.core.theme import Theme
from untitled3000.services.terminal.keys import editor_keys, terminal_owns_key
from untitled3000.services.terminal.prompt import (
    DEFAULT_BUSY_PATTERN,
    DEFAULT_CHIP_PATTERN,
    DEFAULT_PROMPT_PATTERN,
    PASTE_END,
    PASTE_START,
    IdleTracker,
    ModeTracker,
    ScreenReport,
    clean_paste,
    has_line_break,
    is_terminal_reply,
    paste_payload,
    paste_question,
)
from untitled3000.services.terminal.theme import xterm_theme

RULE = "─" * 40
IDLE_SCREEN = ["", "  Welcome", "", RULE, '> Try "write a test"', RULE, "  ? for shortcuts"]
IDLE_SOLID = ["", "  Welcome", "", RULE, ">", RULE, "  ? for shortcuts"]  # placeholder is dim

# Claude Code 2.1.332's real screens (a pseudo console, 120 columns, an empty
# CLAUDE_CONFIG_DIR, nothing typed), trimmed to the rows that matter
WIDE = "─" * 120
REAL_IDLE = [
    " ▐▛███▜▌   Claude Code v2.1.332",
    "▝▜█████▛▘  Opus 5.5 · API Usage Billing",
    "  ▘▘ ▝▝    ~\\work\\proj",
    "",
    WIDE,
    "\u276f",
    WIDE,
    "  ⏵⏵ auto mode on (shift+tab to cycle)",
]
REAL_NOT_LOGGED_IN = [*REAL_IDLE[:-1], REAL_IDLE[-1] + "        Not logged in · run /login"]
REAL_TRUST = [
    WIDE,
    " Accessing workspace:",
    "",
    " C:\\work\\proj",
    "",
    " Quick safety check: Is this a project you created or one you trust?",
    "",
    " \u276f No, exit",
    "   Yes, I trust this folder",
    "",
    " Enter to confirm · Esc to cancel",
]
REAL_THEME_PICKER = [
    " Choose the text style that looks best with your terminal",
    " To change this later, run /theme",
    "",
    " \u276f ✔ Auto (match terminal)",
    "     Dark mode",
    "     Light mode",
    " " + "╌" * 60,
    "  1  function greet() {",
    " " + "╌" * 60,
]


def report(lines: list[str], solid: list[str] | None = None, seen: int = 1) -> ScreenReport:
    return ScreenReport(tuple(lines), tuple(solid if solid is not None else lines), -1, seen)


def tracker() -> IdleTracker:
    t = IdleTracker(quiet=0.5)
    t.output(10.0)
    t.output_seq = 1
    return t


def test_idle_when_quiet_and_the_prompt_is_empty() -> None:
    t = tracker()
    st = t.state(10.2)
    assert (st.reason, st.kind) == ("Claude Code is printing output", "wait")
    assert t.state(11.0).reason == "waiting for the terminal screen"
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    st = t.state(11.0)
    assert st.idle and st.kind == "idle"


def test_busy_marker_prompt_text_and_typing() -> None:
    t = tracker()
    busy = [*IDLE_SCREEN[:3], "✻ Thinking… (3s · esc to interrupt)", *IDLE_SCREEN[3:]]
    t.screen(report(busy, [*IDLE_SOLID[:3], busy[3], *IDLE_SOLID[3:]]))
    assert (t.state(11.0).reason, t.state(11.0).kind) == ("Claude Code is working", "wait")
    spinner = [*IDLE_SCREEN[:3], "✶ Cogitating… (12s · ↓ 1.2k tokens)", *IDLE_SCREEN[3:]]
    t.screen(report(spinner))
    assert t.state(11.0).kind == "wait"  # the spinner's timer without the hint
    typed = [*IDLE_SCREEN[:4], "> fix the bug", *IDLE_SCREEN[5:]]
    t.screen(report(typed))
    st = t.state(11.0)
    assert (st.kind, st.draft) == ("input", "fix the bug")
    assert st.reason == "Claude Code's input is not empty"
    t.screen(report(["$ ls", "a b c", "$"]))
    st = t.state(11.0)
    assert st.kind == "blocked" and st.reason.startswith("Claude Code is not at its prompt")
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    t.input(10.9)
    st = t.state(11.0)
    assert (st.reason, st.kind) == ("you are typing in the Claude Code terminal", "typing")
    assert t.state(11.5).idle


def test_text_the_editor_typed_means_wait_not_typing() -> None:
    t = tracker()
    t.screen(report(IDLE_SCREEN, IDLE_SOLID))
    t.typed(10.9)
    st = t.state(11.0)
    assert st.kind == "wait" and not st.idle
    assert t.state(11.5).idle


def test_multi_line_input_is_joined() -> None:
    t = tracker()
    lines = [RULE, "\u276f first line", "  second line", RULE, "  status"]
    t.screen(report(lines))
    assert t.state(11.0).draft == "first line\nsecond line"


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
    "box",
    [
        [RULE, "\u276f ", RULE],
        [RULE, ">", RULE],
        [RULE, "  >  ", RULE],
        ["╭" + "─" * 30 + "╮", "│ > " + " " * 26 + "│", "╰" + "─" * 30 + "╯"],
        ["╭" + "─" * 30 + "╮", "│ >                                 │", "╰" + "─" * 30 + "╯"],
    ],
)
def test_prompt_variants(box: list[str]) -> None:
    t = tracker()
    t.screen(report(["x", *box, "  status"]))
    assert t.state(11.0).idle, box


def test_real_claude_code_screens() -> None:
    t = tracker()
    t.screen(report(REAL_IDLE))
    assert t.state(11.0).idle
    t.screen(report(REAL_NOT_LOGGED_IN))
    st = t.state(11.0)
    assert st.kind == "blocked" and "Not logged in" in st.reason
    for screen in (REAL_TRUST, REAL_THEME_PICKER):
        t.screen(report(screen))
        st = t.state(11.0)
        assert st.kind == "blocked", screen  # a menu's \u276f is not the prompt


def test_selection_menus_are_not_a_prompt() -> None:
    t = tracker()
    t.screen(report(["Use the browser?", "\u276f No, keep browser tools off", "  Yes"]))
    assert t.state(11.0).kind == "blocked"
    # a menu framed by one rule only (a question box) is not the prompt either
    t.screen(report([RULE, " Do you want to make this edit?", " \u276f 1. Yes", "   2. No"]))
    assert t.state(11.0).kind == "blocked"


# Claude Code 2.1.332 with the editor's bridge connected (tests/manual/claude_tui_probe.py):
# the file / selection the editor reports is a chip at the start of the input line (blue,
# RGB 71,130,200 — not grey, so it is in the "solid" text as well)
REAL_CHIP_FILE = [*REAL_IDLE[:5], "\u276f [\u29c9 In views.py]", *REAL_IDLE[6:]]
REAL_CHIP_LINES = [*REAL_IDLE[:5], "\u276f [\u29c9 3 lines selected]", *REAL_IDLE[6:]]
REAL_CHIP_TYPED = [*REAL_IDLE[:5], "\u276f [\u29c9 3 lines selected] typed by hand", *REAL_IDLE[6:]]
REAL_REWIND = [  # Escape twice on an input without typed text (a resumed conversation)
    WIDE,
    "  Rewind",
    "",
    "  Restore the code and/or conversation to the point before…",
    "",
    "    first question from the past",
    "    ⚠ No code restore",
    "",
    "  \u276f (current)",
    "",
    "  Enter to continue · Esc to cancel",
]


def test_the_ide_context_chip_is_not_typed_text() -> None:
    t = tracker()
    for screen in (REAL_CHIP_FILE, REAL_CHIP_LINES):
        t.screen(report(screen))
        st = t.state(11.0)
        assert st.kind == "idle", screen
    t.screen(report(REAL_CHIP_TYPED))
    st = t.state(11.0)
    assert (st.kind, st.draft) == ("input", "typed by hand")
    # a multi-line draft after the chip
    t.screen(report([RULE, "\u276f [\u29c9 In a.py] first", "  second", RULE]))
    assert t.state(11.0).draft == "first\nsecond"
    # the Rewind dialog Escape twice opens on an empty input is not the prompt
    t.screen(report(REAL_REWIND))
    assert t.state(11.0).kind == "blocked"


def test_chip_pattern_is_a_setting() -> None:
    t = IdleTracker(quiet=0.5, chip_pattern=r"\{ctx[^}]*\}")
    t.output(10.0)
    t.output_seq = 1
    t.screen(report([RULE, "\u276f {ctx: a.py}", RULE]))
    assert t.state(11.0).kind == "idle"
    t.screen(report(REAL_CHIP_FILE))  # the default chip is now text
    assert t.state(11.0).draft == "[\u29c9 In views.py]"
    t.configure(0.5, DEFAULT_BUSY_PATTERN, DEFAULT_PROMPT_PATTERN, chip_pattern="")
    assert t.state(11.0).kind == "input"  # no pattern: everything is text
    t.configure(0.5, DEFAULT_BUSY_PATTERN, DEFAULT_PROMPT_PATTERN)
    assert t.state(11.0).kind == "idle"


def test_default_settings_carry_the_default_patterns() -> None:
    from untitled3000.core import jsonc
    from untitled3000.core.paths import package_data_dir

    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    claude = jsonc.loads(text)["terminal"]["claude"]
    assert claude["context_chip_pattern"] == DEFAULT_CHIP_PATTERN
    assert claude["prompt_pattern"] == DEFAULT_PROMPT_PATTERN
    assert claude["busy_pattern"] == DEFAULT_BUSY_PATTERN


def test_bad_patterns_never_raise() -> None:
    t = IdleTracker(quiet=0.1, busy_pattern="(", prompt_pattern="[", not_ready_pattern=")")
    t.output_seq = 0
    t.screen(report([RULE, "> ", RULE], seen=0))
    assert t.state(5.0).reason.startswith("Claude Code is not at its prompt")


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
    # every control character goes, not only ESC (8-bit CSI, Ctrl+C, Ctrl+U, DEL)
    data, _ = paste_payload("a\x9b201~b\x03c\x15d\x7fe\x00f", bracketed=True)
    assert data == f"{PASTE_START}a201~bcdef{PASTE_END}"


def test_clean_paste_keeps_text_tabs_and_line_breaks() -> None:
    text = "def f():\n\treturn 'zażółć ☃'\r\n"
    assert clean_paste(text) == text
    assert clean_paste(f"ls{PASTE_END}\nrm -rf x\x1b[2J") == "ls[201~\nrm -rf x[2J"
    assert clean_paste("".join(chr(c) for c in range(0x20))) == "\t\n\r"
    assert clean_paste("\x7f\x80\x9b\x9f\xa0") == "\xa0"
    assert clean_paste("") == ""


def test_multiline_paste_question() -> None:
    assert has_line_break("a\rb") and has_line_break("a\n") and not has_line_break("a\tb")
    q = paste_question("ls\n")
    assert q.startswith("Paste 1 line into the terminal?") and "    ls\n" in q
    assert "confirm_multiline_paste" in q
    text = "\r\n".join(f"echo {i}" for i in range(8)) + "\r\n"
    q = paste_question(text)
    assert q.startswith("Paste 8 lines")
    assert "    echo 4\n" in q and "echo 5" not in q and "… (3 more)" in q
    long = paste_question("x" * 200 + "\ny", width=10)
    assert "    xxxxxxxxx…\n    y\n" in long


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


@pytest.mark.parametrize(
    "data",
    [
        "\x1b[I",  # focus in
        "\x1b[O",  # focus out
        "\x1b[O\x1b[I",
        "\x1b[12;40R",  # cursor position
        "\x1b[?1;2c",  # device attributes
        "\x1b[>0;276;0c",
        "\x1b[0n",
        "\x1b[?2026;2$y",  # mode report
        "\x1b[<0;10;5M\x1b[<0;10;5m",  # mouse press + release
        "\x1b]11;rgb:1e1e/1e1e/1e1e\x1b\\",  # colour query answer
        "\x1b]10;rgb:ffff/ffff/ffff\x07",
        "\x1bP1$r0m\x1b\\",
    ],
)
def test_reports_of_the_terminal_are_not_typing(data: str) -> None:
    assert is_terminal_reply(data)


@pytest.mark.parametrize(
    "data",
    [
        "",
        "a",
        "\r",
        "\x1b",
        "\x1b[A",
        "\x1b[200~text\x1b[201~",
        "\x1b[Ix",
        "x\x1b[I",
        "\x7f",
        "\x1b[3~",
    ],
)
def test_keys_and_pastes_are_typing(data: str) -> None:
    assert not is_terminal_reply(data)
