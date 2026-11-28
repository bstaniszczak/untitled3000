r"""Typing a prompt into a running Claude Code — the pure half of the terminal's
:class:`~untitled3000.core.claude_target.PromptSink` (no wx, no clock of its own).

**When is Claude Code "idle at its prompt"?** Claude Code is a full-screen TUI (Ink): it
hides the real terminal cursor and draws its own, so "the cursor is on the prompt line"
cannot be read from the cursor position. :class:`IdleTracker` therefore combines:

1. **quiet output** — nothing was printed for ``quiet`` seconds (a working Claude Code
   animates its spinner several times per second);
2. **a screen report taken after that quiet period** (the view sends the visible lines when
   the output settles, :class:`ScreenReport`) in which
   a. no **busy marker** is visible (``busy_pattern``, default ``esc to interrupt`` — the
      hint Claude Code shows while it works),
   b. a **prompt line** is visible near the bottom (``prompt_pattern``, default a line
      starting with ``>`` or U+276F, optionally inside a ``│`` box border),
   c. the **input is empty** after the prompt marker — the report's ``solid`` lines blank
      every *dim* cell, so the grey placeholder (``Try "…"``) counts as empty while text the
      user typed does not;
3. **the user is not typing** — no keystroke for ``quiet`` seconds.

Anything else is "busy" with a readable reason; the terminal then queues the prompt (or
refuses it) and re-checks after every new screen report. The patterns are settings
(``terminal.claude.*``), so a changed Claude Code UI needs no code change.

:func:`paste_payload` turns the text into what is written to the PTY: one bracketed paste
(``ESC[200~ … ESC[201~``, only when the program enabled mode 2004 — tracked from its output
by :class:`ModeTracker`), escape characters removed (the text can never end the paste early
or inject control sequences), line breaks as ``\r``; a trailing line break means "submit":
Enter is sent separately after the paste.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DEFAULT_QUIET = 0.7  # s
DEFAULT_BUSY_PATTERN = r"esc to interrupt"
#: ``>`` or U+276F at the start of a line, optionally after a ``│`` box border
DEFAULT_PROMPT_PATTERN = r"^\s*[\u2502|]?\s*[>\u276f](\s|$)"
PROMPT_SEARCH_ROWS = 12  # the prompt must be among the last rows with content

PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"
_MODE_RE = re.compile(r"\x1b\[\?([0-9;]+)([hl])")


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


@dataclass
class IdleTracker:
    """Idle-at-prompt heuristic of one Claude Code terminal (see the module docstring).
    Times are monotonic seconds supplied by the caller."""

    quiet: float = DEFAULT_QUIET
    busy_pattern: str = DEFAULT_BUSY_PATTERN
    prompt_pattern: str = DEFAULT_PROMPT_PATTERN
    last_output: float = float("-inf")
    last_input: float = float("-inf")
    output_seq: int = 0  # output deliveries so far
    report: ScreenReport | None = None
    _busy: re.Pattern[str] | None = field(default=None, repr=False)
    _prompt: re.Pattern[str] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.configure(self.quiet, self.busy_pattern, self.prompt_pattern)

    def configure(self, quiet: float, busy_pattern: str, prompt_pattern: str) -> None:
        self.quiet = max(0.05, float(quiet))
        self.busy_pattern, self.prompt_pattern = busy_pattern, prompt_pattern
        self._busy = _compile(busy_pattern)
        self._prompt = _compile(prompt_pattern)

    def output(self, now: float) -> None:
        self.last_output = now
        self.output_seq += 1

    def input(self, now: float) -> None:
        self.last_input = now

    def screen(self, report: ScreenReport) -> None:
        if report.seen >= self.output_seq:
            self.report = report

    def state(self, now: float) -> IdleState:
        if now - self.last_output < self.quiet:
            return IdleState(False, "Claude Code is printing output")
        if now - self.last_input < self.quiet:
            return IdleState(False, "you are typing in the terminal")
        rep = self.report
        if rep is None or rep.seen < self.output_seq:
            return IdleState(False, "waiting for the terminal screen")
        if self._busy is not None and any(self._busy.search(ln) for ln in rep.lines):
            return IdleState(False, "Claude Code is working")
        found = self.find_prompt(rep)
        if found is None:
            return IdleState(False, "Claude Code is not at its prompt")
        if found:
            return IdleState(False, "the prompt already contains text")
        return IdleState(True)

    def find_prompt(self, rep: ScreenReport) -> str | None:
        """The typed text after the bottom-most prompt marker (``""`` = empty input), or
        ``None`` without a prompt among the last :data:`PROMPT_SEARCH_ROWS` rows with
        content."""
        if self._prompt is None:
            return None
        rows = [i for i, ln in enumerate(rep.lines) if ln.strip()]
        for i in reversed(rows[-PROMPT_SEARCH_ROWS:]):
            line = rep.lines[i]
            m = self._prompt.search(line)
            if m is None:
                continue
            solid = rep.solid[i] if i < len(rep.solid) else line
            return _strip_box(solid[m.end() :])
        return None


def _compile(pattern: str) -> re.Pattern[str] | None:
    if not pattern:
        return None
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return None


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
def paste_payload(text: str, *, bracketed: bool) -> tuple[str, bool]:
    """``(data, submit)``: what to write for ``text`` — one (bracketed) paste — and whether
    to press Enter after it (``text`` ended with a line break)."""
    body = text.replace("\x1b", "").replace("\r\n", "\n").replace("\r", "\n")
    submit = body.endswith("\n")
    body = body.rstrip("\n").replace("\n", "\r")
    if not body:
        return "", submit
    return (PASTE_START + body + PASTE_END if bracketed else body), submit
