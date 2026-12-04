r"""Typing a prompt into a running Claude Code — the pure half of the terminal's
:class:`~untitled3000.core.claude_target.PromptSink` (no wx, no clock of its own).

**When is Claude Code "idle at its prompt"?** Claude Code is a full-screen TUI (Ink): it
hides the real terminal cursor and draws its own, so "the cursor is on the prompt line"
cannot be read from the cursor position. :class:`IdleTracker` therefore combines:

1. **quiet output** — nothing was printed for ``quiet`` seconds (a working Claude Code
   animates its spinner several times per second);
2. **a screen report taken after that quiet period** (the view sends the visible lines when
   the output settles, :class:`ScreenReport`) in which
   a. no **busy marker** is visible (``busy_pattern``: ``esc to interrupt`` or the
      spinner's ``… (12s`` timer),
   b. no **not-ready marker** (``not_ready_pattern``, default ``Not logged in``),
   c. the **input box** is the bottom-most block framed by two horizontal rules
      (``────``, or a ``╭──╮`` … ``╰──╯`` box) whose first line starts with the prompt
      marker (``prompt_pattern``: ``U+276F`` / ``>``). Menus — the folder-trust question, the
      theme picker, a permission question — use the same ``U+276F`` as their cursor but are not
      framed like that, so they never count as the prompt;
   d. the **input is empty** — every cell after the marker (and every further line of the
      box) is blank in the report's ``solid`` lines, which blank *dim / grey* cells, so the
      placeholder (``Try "…"``) counts as empty while typed text does not — and neither
      does the **IDE context chip** (``chip_pattern``): with the editor's bridge connected
      Claude Code shows the current file / selection as ``[⧉ In views.py]`` or
      ``[⧉ 3 lines selected]`` (blue, not grey) right after the marker, as part of the
      input line; it is context Claude Code attaches by itself, not typed text;
3. **the user is not typing** — no keystroke for ``quiet`` seconds (text the editor typed
   itself only counts as "Claude Code is about to work").

Verified against Claude Code 2.1.332's real screens (a pseudo console, an empty
``CLAUDE_CONFIG_DIR``, nothing typed): idle = ``────`` / ``U+276F`` / ``────`` / status line;
the trust question lists ``U+276F No, exit`` without rules around it; the onboarding's theme
picker ``U+276F ✔ Auto (match terminal)`` likewise; without credentials the status line says
``Not logged in · run /login``. With the bridge connected (``selection_changed``) the
input line reads ``U+276F [⧉ In views.py]`` (caret only) / ``U+276F [⧉ 3 lines selected]``;
typed text follows the chip (``U+276F [⧉ In views.py] my text``). Escape twice clears the
typed text and keeps the chip — but on an input with **no** typed text (only the chip, or
nothing) Escape twice opens Claude Code's **Rewind** dialog ("Restore the code and/or
conversation to the point before…"), which swallows a paste: the clear keys are only typed
when there is text to clear, and the terminal checks the cleared screen before pasting.

:meth:`IdleTracker.state` answers an :class:`IdleState` whose ``kind`` tells the terminal
what to do: ``idle`` → type now; ``wait`` (working, printing, starting) → the prompt may
wait; ``input`` (``draft`` = the text in Claude Code's input) → ask the user; ``typing`` /
``blocked`` (a dialog, not logged in, no prompt) → refuse. The patterns are settings
(``terminal.claude.*``), so a changed Claude Code UI needs no code change.

:func:`paste_payload` turns the text into what is written to the PTY: one bracketed paste
(``ESC[200~ … ESC[201~``, only when the program enabled mode 2004 — tracked from its output
by :class:`ModeTracker`), control characters removed (:func:`clean_paste`: the text can
never end the paste early or inject control sequences), line breaks as ``\r``; a trailing
line break means "submit": Enter is sent separately after the paste.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

DEFAULT_QUIET = 0.7  # s
#: Claude Code's "working" markers: the interrupt hint, or the spinner's timer
#: (``✻ Thinking… (12s · ↓ 1.2k tokens)``).
DEFAULT_BUSY_PATTERN = r"esc to interrupt|\u2026\s*\(\d+(\.\d+)?[smh]\b"
#: ``>`` or U+276F at the start of a line, optionally after a ``│`` box border
DEFAULT_PROMPT_PATTERN = r"^\s*[\u2502|]?\s*[>\u276f](\s|$)"
#: Claude Code cannot take a prompt (it would only answer with an error).
DEFAULT_NOT_READY_PATTERN = r"Not logged in"
#: Claude Code's IDE context chip in its input line (``[⧉ In views.py]``,
#: ``[⧉ 3 lines selected]``, U+29C9) — context it attaches by itself, not typed text.
DEFAULT_CHIP_PATTERN = r"\[\u29c9[^\]]*\]"
PROMPT_SEARCH_ROWS = 12  # the input box must be among the last rows with content
#: Escape twice ("Esc again to clear") clears the text typed in Claude Code's input —
#: checked in the real 2.1.332 TUI (Ctrl+L, its ``chat:clearInput`` binding, did not clear
#: it there); the keys are written :data:`CLEAR_KEY_DELAY` apart (two Escapes at once read
#: as Alt+Escape). Only typed when the input holds text: on an empty input (the IDE chip
#: alone counts as empty) Escape twice opens the Rewind dialog.
CLEAR_INPUT = ("\x1b", "\x1b")
CLEAR_KEY_DELAY = 0.35  # s
#: After the clear keys the paste waits for a screen report showing the empty input — at
#: most this long; then the prompt is not typed (never mixed into text that stayed).
CLEAR_VERIFY_MAX = 3.0  # s
#: Enter is pressed only once the output after the paste was quiet this long (at most
#: :data:`SUBMIT_SETTLE_MAX` s more), so Claude Code has taken the whole paste.
SUBMIT_SETTLE = 0.1  # s
SUBMIT_SETTLE_MAX = 2.0  # s

PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"
_MODE_RE = re.compile(r"\x1b\[\?([0-9;]+)([hl])")
#: what the terminal itself sends to the program, never a key the user pressed: focus in /
#: out, cursor position, device attributes, device status, mode reports, mouse reports
#: (CSI), and the answers to OSC / DCS queries
_REPLY_RE = re.compile(
    "(?:"
    r"\x1b\[[IO]"
    r"|\x1b\[\d+;\d+R"
    r"|\x1b\[[?>=]?[\d;]*c"
    r"|\x1b\[\??\d+n"
    r"|\x1b\[\??[\d;]+\$y"
    r"|\x1b\[<\d+;\d+;\d+[Mm]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1bP[^\x1b]*\x1b\\"
    ")+"
)


def is_terminal_reply(data: str) -> bool:
    """``data`` (what the terminal page sends to the program) holds only reports of the
    terminal itself (focus in / out, cursor position, device attributes, mouse, OSC / DCS
    answers) - nothing the user typed. Claude Code turns focus reports on, so giving the
    terminal the focus sends one."""
    return bool(data) and _REPLY_RE.fullmatch(data) is not None


#: Control characters pasted text never carries: C0 except tab / line feed / carriage
#: return (ESC included), DEL and the C1 range (U+0080 to U+009F, e.g. U+009B = CSI).
_PASTE_CONTROLS = re.compile("[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]")
#: a horizontal rule of the input box (U+2500 box lines, 2.1.x), or a rounded box edge
_RULE = re.compile(
    r"^\s*[\u256d\u2570\u251c\u250c\u2514]?\u2500{8,}[\u256e\u256f\u2524\u2510\u2518]?\s*$"
)

type IdleKind = Literal["idle", "wait", "input", "typing", "blocked"]


@dataclass(frozen=True, slots=True)
class ScreenReport:
    """What the view saw when the output settled: the visible lines (``lines``), the same
    lines with dim cells blanked (``solid``), the cursor row and the output counter at
    that moment (``seen`` — a report older than the latest output is ignored)."""

    lines: tuple[str, ...]
    solid: tuple[str, ...]
    cursor_row: int = -1
    seen: int = 0


@dataclass(frozen=True, slots=True)
class IdleState:
    idle: bool
    reason: str = ""
    kind: IdleKind = "wait"
    draft: str = ""  # kind "input": the text in Claude Code's input


@dataclass
class IdleTracker:
    """Idle-at-prompt heuristic of one Claude Code terminal (see the module docstring).
    Times are monotonic seconds supplied by the caller."""

    quiet: float = DEFAULT_QUIET
    busy_pattern: str = DEFAULT_BUSY_PATTERN
    prompt_pattern: str = DEFAULT_PROMPT_PATTERN
    not_ready_pattern: str = DEFAULT_NOT_READY_PATTERN
    chip_pattern: str = DEFAULT_CHIP_PATTERN
    last_output: float = float("-inf")
    last_input: float = float("-inf")  # the user's keystrokes
    last_typed: float = float("-inf")  # text the editor typed (a prompt)
    output_seq: int = 0  # output deliveries so far
    report: ScreenReport | None = None
    _busy: re.Pattern[str] | None = field(default=None, repr=False)
    _prompt: re.Pattern[str] | None = field(default=None, repr=False)
    _not_ready: re.Pattern[str] | None = field(default=None, repr=False)
    _chip: re.Pattern[str] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.configure(
            self.quiet,
            self.busy_pattern,
            self.prompt_pattern,
            self.not_ready_pattern,
            self.chip_pattern,
        )

    def configure(
        self,
        quiet: float,
        busy_pattern: str,
        prompt_pattern: str,
        not_ready_pattern: str = DEFAULT_NOT_READY_PATTERN,
        chip_pattern: str = DEFAULT_CHIP_PATTERN,
    ) -> None:
        self.quiet = max(0.05, float(quiet))
        self.busy_pattern, self.prompt_pattern = busy_pattern, prompt_pattern
        self.not_ready_pattern, self.chip_pattern = not_ready_pattern, chip_pattern
        self._busy = _compile(busy_pattern)
        self._prompt = _compile(prompt_pattern)
        self._not_ready = _compile(not_ready_pattern)
        self._chip = _compile(chip_pattern)

    def output(self, now: float) -> None:
        self.last_output = now
        self.output_seq += 1

    def input(self, now: float) -> None:
        """The user pressed a key in the terminal."""
        self.last_input = now

    def typed(self, now: float) -> None:
        """The editor typed a prompt: Claude Code is about to work (wait, never "typing")."""
        self.last_typed = now

    def screen(self, report: ScreenReport) -> None:
        if report.seen >= self.output_seq:
            self.report = report

    def state(self, now: float) -> IdleState:
        if now - self.last_typed < self.quiet:
            return IdleState(False, "Claude Code is taking the last prompt", "wait")
        if now - self.last_output < self.quiet:
            return IdleState(False, "Claude Code is printing output", "wait")
        if now - self.last_input < self.quiet:
            return IdleState(False, "you are typing in the Claude Code terminal", "typing")
        rep = self.report
        if rep is None or rep.seen < self.output_seq:
            return IdleState(False, "waiting for the terminal screen", "wait")
        if self._busy is not None and any(self._busy.search(ln) for ln in rep.lines):
            return IdleState(False, "Claude Code is working", "wait")
        if self._not_ready is not None:
            hit = next((m for ln in rep.lines if (m := self._not_ready.search(ln))), None)
            if hit is not None:
                return IdleState(False, f"Claude Code says “{hit.group(0)}”", "blocked")
        found = self.find_prompt(rep)
        if found is None:
            return IdleState(
                False,
                "Claude Code is not at its prompt (a question or a dialog is open in its terminal)",
                "blocked",
            )
        if found:
            return IdleState(False, "Claude Code's input is not empty", "input", found)
        return IdleState(True, "", "idle")

    def find_prompt(self, rep: ScreenReport) -> str | None:
        """The typed text in Claude Code's input box (``""`` = empty; several lines joined
        with ``\\n``; IDE context chips left out), or ``None`` when no input box is among
        the last :data:`PROMPT_SEARCH_ROWS` rows with content (see the module docstring)."""
        if self._prompt is None:
            return None
        rows = [i for i, ln in enumerate(rep.lines) if ln.strip()]
        recent = rows[-PROMPT_SEARCH_ROWS:]
        rules = [i for i in recent if _RULE.match(rep.lines[i])]
        # the bottom-most pair of rules with the prompt marker right below the upper one
        for lower_idx in range(len(rules) - 1, 0, -1):
            top, bottom = rules[lower_idx - 1], rules[lower_idx]
            body = [i for i in range(top + 1, bottom) if rep.lines[i].strip()]
            if not body:
                continue
            first = body[0]
            m = self._prompt.search(rep.lines[first])
            if m is None:
                continue
            parts = [_strip_box(self._without_chips(self._solid(rep, first)[m.end() :]))]
            parts += [_strip_box(_unbox(self._solid(rep, i))) for i in body[1:]]
            return "\n".join(p for p in parts if p)
        return None

    def _without_chips(self, text: str) -> str:
        return self._chip.sub(" ", text) if self._chip is not None else text

    @staticmethod
    def _solid(rep: ScreenReport, i: int) -> str:
        return rep.solid[i] if i < len(rep.solid) else rep.lines[i]


#: a turn is not over before this many seconds after the prompt was submitted (Claude Code
#: may redraw its empty prompt once before its "working" line shows)
MIN_TURN_S = 2.0


@dataclass
class TurnWatch:
    """The end of a turn, a **heuristic** on top of :class:`IdleTracker`: armed when the
    editor submitted a prompt (Enter pressed), over once Claude Code printed something since
    (``output_seq`` moved), at least :data:`MIN_TURN_S` passed and the idle heuristic says
    it is back at its prompt (``idle``, or ``input`` = the user already typed the next
    one). A dialog (permission question) or the "working" line keep it running. It cannot
    tell a turn that ended from one that waits for nothing visible."""

    seq: int  # IdleTracker.output_seq when the prompt was submitted
    at: float  # monotonic seconds of the submit

    def finished(self, kind: str, output_seq: int, now: float) -> bool:
        return output_seq > self.seq and now - self.at >= MIN_TURN_S and kind in ("idle", "input")


def _compile(pattern: str) -> re.Pattern[str] | None:
    if not pattern:
        return None
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return None


def _unbox(text: str) -> str:
    s = text.strip()
    return s[1:] if s.startswith(("│", "|")) else s


def _strip_box(text: str) -> str:
    return text.strip().rstrip("│|").strip()


# == terminal modes ==========================================================================
@dataclass
class ModeTracker:
    """DEC private modes a program switched on in its output — here only bracketed paste
    (2004). Sequences split across two chunks are kept until complete."""

    bracketed_paste: bool = False
    _tail: str = ""

    def feed(self, text: str) -> None:
        data = self._tail + text
        for m in _MODE_RE.finditer(data):
            if "2004" in m.group(1).split(";"):
                self.bracketed_paste = m.group(2) == "h"
        cut = data.rfind("\x1b")
        self._tail = data[cut:] if cut >= 0 and len(data) - cut < 16 else ""


# == the payload =============================================================================
def clean_paste(text: str) -> str:
    """``text`` without control characters except tab and line breaks: no escape sequence
    can end a bracketed paste early (``ESC[201~``) and run the rest as typed, or reach the
    program as keys (Ctrl+C, Escape, cursor moves)."""
    return _PASTE_CONTROLS.sub("", text)


def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def has_line_break(text: str) -> bool:
    """Whether pasting ``text`` outside a bracketed paste presses Enter at least once."""
    return "\n" in text or "\r" in text


def paste_question(text: str, *, preview: int = 5, width: int = 80) -> str:
    """The question before ``text`` (with a line break) is pasted into a program that did
    not ask for bracketed paste: how many lines, the first ``preview`` of them (cut at
    ``width``), what happens, how to turn the question off."""
    lines = _lines(text)
    n = len(lines)
    shown = [line if len(line) <= width else line[: width - 1] + "…" for line in lines[:preview]]
    body = "\n".join(f"    {line}" for line in shown)
    if n > preview:
        body += f"\n    … ({n - preview} more)"
    what = "1 line" if n == 1 else f"{n} lines"
    return (
        f"Paste {what} into the terminal?\n\n{body}\n\n"
        "The program in this terminal did not ask for a protected (bracketed) paste: every "
        "line break presses Enter, so each line runs as a command as soon as it arrives.\n\n"
        'Setting "terminal": {"confirm_multiline_paste": false} turns this question off.'
    )


def paste_payload(text: str, *, bracketed: bool) -> tuple[str, bool]:
    """``(data, submit)``: what to write for ``text`` — one (bracketed) paste — and whether
    to press Enter after it (``text`` ended with a line break). Control characters are
    removed first (:func:`clean_paste`)."""
    body = clean_paste(text).replace("\r\n", "\n").replace("\r", "\n")
    submit = body.endswith("\n")
    body = body.rstrip("\n").replace("\n", "\r")
    if not body:
        return "", submit
    return (PASTE_START + body + PASTE_END if bracketed else body), submit
