"""A tiny terminal model for the MicroPython REPL pane (wx-free, pure).

Board output is terminal text: MicroPython's line editor (``shared/readline``) echoes what
is typed, redraws the line for history recall / completion / editing in the middle of the
line with relative cursor moves and "erase to end of line", and ends lines with ``\\r\\n``.
This model understands exactly that subset:

* printable text **overwrites** at the cursor (padding with spaces past the end),
* ``\\r`` (column 0), ``\\n`` (next line, column 0 — the board's output is cooked),
  ``\\b`` (one column left), ``\\t`` (next multiple of 8),
* ``ESC [ n D`` / ``C`` (left / right), ``ESC [ n A`` / ``B`` (up / down), ``ESC [ n G``
  (column), ``ESC [ K`` (erase to end of line; ``1K`` start, ``2K`` whole line),
* every other escape sequence (``ESC [ … m`` colours, ``ESC ] …`` titles) is swallowed,
  also when it is split across two feeds; other control characters are ignored.

Every character carries a style number (stdout / stderr / info …) so the pane can colour
it. ``max_lines`` caps the scrollback (oldest lines dropped in chunks). :meth:`feed`
returns a :class:`Damage` that tells the view what to redraw: in practice only the last
line or two, so long sessions stay cheap.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_LINE = 8192  # characters; longer lines (a program printing without newlines) wrap
_ESC_LIMIT = 64  # an unterminated escape sequence longer than this is dropped


@dataclass(frozen=True, slots=True)
class Damage:
    """What changed since the previous feed.

    ``trimmed``: lines dropped from the top (delete them first); ``first_row``: the first
    row (after trimming) whose text or style changed — redraw from it to the end;
    ``len(lines)`` when only the cursor moved.
    """

    first_row: int
    trimmed: int = 0


class Terminal:
    def __init__(self, max_lines: int = 5000) -> None:
        self.max_lines = max(50, int(max_lines))
        self.lines: list[str] = [""]
        self.attrs: list[str] = [""]  # one chr(style) per character of the line
        self.row = 0
        self.col = 0
        self.trimmed_total = 0  # lines dropped since creation (absolute row = row + this)
        self._pending = ""  # an escape sequence split across feeds

    # ------------------------------------------------------------------ queries

    @property
    def cursor(self) -> tuple[int, int]:
        return self.row, self.col

    def text(self) -> str:
        return "\n".join(self.lines)

    def current_line(self) -> str:
        return self.lines[self.row]

    def at_line_start(self) -> bool:
        """The cursor is at the start of an empty last line (info text can go here)."""
        return self.col == 0 and self.lines[self.row] == "" and self.row == len(self.lines) - 1

    # ------------------------------------------------------------------ changes

    def clear(self) -> Damage:
        """Drop the scrollback but keep the cursor line (the prompt the board is editing)."""
        drop = self.row
        self.lines = [self.lines[self.row]]
        self.attrs = [self.attrs[self.row]]
        self.row = 0
        self.trimmed_total += drop
        return Damage(0, drop)

    def set_max_lines(self, n: int) -> None:
        self.max_lines = max(50, int(n))

    def feed(self, text: str, style: int = 0) -> Damage:
        first = len(self.lines)  # nothing changed yet
        if self._pending:
            text = self._pending + text
            self._pending = ""
        i, n = 0, len(text)
        while i < n:
            c = text[i]
            if c >= " " and c != "\x7f":
                j = i + 1
                while j < n and text[j] >= " " and text[j] != "\x7f":
                    j += 1
                first = min(first, self._put(text[i:j], style))
                i = j
                continue
            if c == "\r":
                self.col = 0
            elif c == "\n":
                first = min(first, self._newline())
            elif c == "\b":
                self.col = max(0, self.col - 1)
            elif c == "\t":
                stop = (self.col // 8 + 1) * 8
                if stop > len(self.lines[self.row]):
                    first = min(first, self._put(" " * (stop - self.col), style))
                else:
                    self.col = stop
            elif c == "\x1b":
                end = self._escape(text, i)
                if end < 0:  # incomplete: keep it for the next feed
                    rest = text[i:]
                    self._pending = rest if len(rest) <= _ESC_LIMIT else ""
                    break
                changed = self._csi(text[i:end])
                if changed:
                    first = min(first, self.row)
                i = end
                continue
            i += 1
        trimmed = self._trim()
        return Damage(max(0, first - trimmed), trimmed)

    # ------------------------------------------------------------------ internals

    def _put(self, s: str, style: int) -> int:
        """Write ``s`` at the cursor (overwrite). Returns the first changed row."""
        first = self.row
        while s:
            line = self.lines[self.row]
            if self.col >= MAX_LINE:
                first = min(first, self._newline())
                continue
            room = MAX_LINE - self.col
            part, s = s[:room], s[room:]
            attr = self.attrs[self.row]
            if self.col > len(line):
                pad = self.col - len(line)
                line += " " * pad
                attr += "\x00" * pad
            end = self.col + len(part)
            self.lines[self.row] = line[: self.col] + part + line[end:]
            self.attrs[self.row] = attr[: self.col] + chr(style) * len(part) + attr[end:]
            self.col = end
        return first

    def _newline(self) -> int:
        """Cursor to the start of the next line (appended at the end). Returns the first
        row the view must redraw."""
        self.row += 1
        self.col = 0
        if self.row == len(self.lines):
            self.lines.append("")
            self.attrs.append("")
            return self.row - 1  # the previous last line now ends with a line break
        return len(self.lines)

    @staticmethod
    def _escape(text: str, i: int) -> int:
        """End index of the escape sequence at ``text[i]`` (ESC), or -1 if incomplete."""
        n = len(text)
        if i + 1 >= n:
            return -1
        kind = text[i + 1]
        if kind == "[":
            j = i + 2
            while j < n and not ("\x40" <= text[j] <= "\x7e"):
                j += 1
            return j + 1 if j < n else -1
        if kind == "]":  # OSC: until BEL or ESC \
            bel = text.find("\x07", i + 2)
            st = text.find("\x1b\\", i + 2)
            ends = [e + 1 for e in (bel,) if e >= 0] + [e + 2 for e in (st,) if e >= 0]
            return min(ends) if ends else -1
        return i + 2  # ESC + one character (ESC 7, ESC c, …)

    def _csi(self, seq: str) -> bool:
        """Apply one escape sequence; True when the line text changed."""
        if len(seq) < 3 or seq[1] != "[":
            return False
        final = seq[-1]
        params = seq[2:-1]
        if params[:1] in ("?", ">", "="):  # private modes: ignore
            return False
        try:
            nums = [int(p) if p else 0 for p in params.split(";")] if params else []
        except ValueError:
            return False
        n = nums[0] if nums else 0
        line = self.lines[self.row]
        if final == "K":
            if n == 0:
                if self.col < len(line):
                    self.lines[self.row] = line[: self.col]
                    self.attrs[self.row] = self.attrs[self.row][: self.col]
                    return True
                return False
            if n == 1:
                k = min(self.col + 1, len(line))
                self.lines[self.row] = " " * k + line[k:]
                self.attrs[self.row] = "\x00" * k + self.attrs[self.row][k:]
                return True
            if n == 2:
                self.lines[self.row] = ""
                self.attrs[self.row] = ""
                return bool(line)
            return False
        if final == "D":
            self.col = max(0, self.col - max(1, n))
        elif final == "C":
            self.col = min(MAX_LINE, self.col + max(1, n))
            if self.col > len(line):
                pad = self.col - len(line)
                self.lines[self.row] = line + " " * pad
                self.attrs[self.row] += "\x00" * pad
                return True
        elif final == "A":
            self.row = max(0, self.row - max(1, n))
            self.col = min(self.col, len(self.lines[self.row]))
        elif final == "B":
            self.row = min(len(self.lines) - 1, self.row + max(1, n))
            self.col = min(self.col, len(self.lines[self.row]))
        elif final == "G":
            self.col = min(MAX_LINE, max(0, n - 1))
            if self.col > len(line):
                pad = self.col - len(line)
                self.lines[self.row] = line + " " * pad
                self.attrs[self.row] += "\x00" * pad
                return True
        return False

    def _trim(self) -> int:
        slack = max(20, self.max_lines // 10)
        if len(self.lines) <= self.max_lines + slack:
            return 0
        drop = len(self.lines) - self.max_lines
        drop = min(drop, self.row)  # never drop the cursor line
        if drop <= 0:
            return 0
        del self.lines[:drop]
        del self.attrs[:drop]
        self.row -= drop
        self.trimmed_total += drop
        return drop
