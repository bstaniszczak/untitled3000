"""The rows of a unified diff shown as text (a pull / merge request's diff tab) → where a
review comment on them goes (pure, no I/O).

:func:`parse_patch_text` reads the text the way git prints it (``diff --git`` / ``---`` /
``+++`` file headers, ``@@ -a,b +c,d @@`` hunk headers, one or several files) and gives
every **row** (0-based line of the text) a :class:`PatchLine` — or None when nothing can be
commented there (file headers, hunk headers, ``\\ No newline at end of file``, text outside
the hunks):

* ``+`` (added) → the **new** side, its new line number;
* ``-`` (removed) → the **old** side, its old line number;
* context (`` `` or an empty row inside a hunk) → the **new** side, keeping the old number
  too (GitLab wants both for an unchanged line).

Hunk rows are counted by the numbers in the ``@@`` header, not by their first character,
so a removed line that looks like a header (``--- x``) stays a removed line. Line numbers
are **1-based**, like git and the hosts' APIs. A ``\\r`` at the end of a row (CRLF text) is
ignored.

:meth:`PatchMap.selection` turns a selection of rows into a :class:`PatchRange` — the first
and the last commentable row, each with its own side (GitHub ``start_side`` / ``side``,
GitLab ``line_range``). Rows that cannot be commented on at the edges are left out; a
selection over two hunks or two files is refused (:class:`RangeError` with a stable
``code``: ``not_in_diff``, ``crosses_hunks``, ``crosses_files``), because neither host
accepts a range across hunks. :meth:`PatchMap.find` is the way back: the row that shows
line N of one side of a file (where an existing review thread goes).

Test vectors: ``tests/vectors/patch_lines/``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

type Side = Literal["old", "new"]
type Kind = Literal[" ", "+", "-"]
type RangeErrorCode = Literal["not_in_diff", "crosses_hunks", "crosses_files"]

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True, slots=True)
class PatchFile:
    """One file of the patch; a path is None for ``/dev/null`` (added / deleted file)."""

    old_path: str | None
    new_path: str | None

    @property
    def path(self) -> str:
        """The path the change is shown under (new path, old one for a deletion)."""
        return self.new_path or self.old_path or ""


@dataclass(frozen=True, slots=True)
class PatchLine:
    """A commentable row: a line of a hunk."""

    row: int  # 0-based row of the text
    file: int  # index into PatchMap.files
    hunk: int  # index of the hunk within its file
    kind: Kind
    old_line: int | None  # 1-based; None for "+"
    new_line: int | None  # 1-based; None for "-"
    text: str = ""  # the line without its "+" / "-" / " " prefix

    @property
    def side(self) -> Side:
        return "old" if self.kind == "-" else "new"

    @property
    def line(self) -> int:
        """The line number on :attr:`side`."""
        n = self.old_line if self.kind == "-" else self.new_line
        assert n is not None
        return n


@dataclass(frozen=True, slots=True)
class PatchRange:
    """A comment's lines: ``start`` .. ``end`` (the same row for a single line)."""

    start: PatchLine
    end: PatchLine

    @property
    def is_range(self) -> bool:
        return self.start.row != self.end.row


class RangeError(ValueError):
    """A selection the hosts would refuse; ``code`` is stable, ``message`` is for people."""

    def __init__(self, code: RangeErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: RangeErrorCode = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PatchMap:
    files: tuple[PatchFile, ...]
    rows: tuple[PatchLine | None, ...]  # one per row of the text

    def at(self, row: int) -> PatchLine | None:
        """The commentable line on ``row`` (None: a header / outside the hunks)."""
        return self.rows[row] if 0 <= row < len(self.rows) else None

    def find(self, file: int, side: Side, line: int) -> PatchLine | None:
        """The row showing ``line`` of the ``side`` version of file ``file``: ``"new"`` →
        a context or added line, ``"old"`` → a context or removed line. None when the line
        is not in the hunks."""
        for pl in self.rows:
            if pl is None or pl.file != file:
                continue
            n = pl.new_line if side == "new" else pl.old_line
            if n == line:
                return pl
        return None

    def selection(self, first_row: int, last_row: int) -> PatchRange:
        """The range a comment on rows ``first_row..last_row`` (inclusive, any order) is
        for. Raises :class:`RangeError` when no row is commentable or the rows lie in two
        hunks / files."""
        a, b = sorted((first_row, last_row))
        picked = [pl for pl in self.rows[max(a, 0) : b + 1] if pl is not None]
        if not picked:
            what = f"line {a + 1}" if a == b else f"lines {a + 1}-{b + 1}"
            raise RangeError(
                "not_in_diff",
                f"{what} of the diff cannot be commented on (a file or hunk header, or "
                "outside the changes)",
            )
        start, end = picked[0], picked[-1]
        if start.file != end.file:
            raise RangeError(
                "crosses_files", "a multi-line comment must stay within one file of the diff"
            )
        if start.hunk != end.hunk:
            raise RangeError(
                "crosses_hunks",
                "a multi-line comment must stay within one hunk (one @@ block) of the diff",
            )
        return PatchRange(start, end)


def _header_path(rest: str, prefix: str) -> str | None:
    """The path of a ``---`` / ``+++`` line (after the marker); None for ``/dev/null``."""
    if rest.endswith("\t"):
        rest = rest[:-1]
    tab = rest.find("\t")  # "name<TAB>timestamp" of plain diff
    if tab >= 0:
        rest = rest[:tab]
    if len(rest) >= 2 and rest.startswith('"') and rest.endswith('"'):
        rest = rest[1:-1]
    if rest == "/dev/null":
        return None
    return rest.removeprefix(prefix)


def _git_paths(rest: str) -> tuple[str | None, str | None]:
    """Best effort for ``diff --git a/X b/Y`` (the ``---`` / ``+++`` lines win)."""
    k = rest.find(" b/")
    if rest.startswith("a/") and k > 0:
        return rest[2:k], rest[k + 3 :]
    return None, None


def parse_patch_text(text: str) -> PatchMap:
    """Map every row of ``text`` (a unified diff) to its commentable line, if any."""
    raw = text.split("\n")
    if raw and raw[-1] == "":
        raw.pop()  # the line end of the last row is not a row of its own
    files: list[PatchFile] = []
    rows: list[PatchLine | None] = []
    # the file being read: its paths so far, the number of hunks seen
    old_path: str | None = None
    new_path: str | None = None
    have_file = False
    hunks = 0
    in_header = False  # between "diff --git" and the first "@@": "---"/"+++" are headers
    old_left = new_left = 0
    old_no = new_no = 0

    def close_file() -> None:
        nonlocal have_file
        if have_file:
            files.append(PatchFile(old_path, new_path))
        have_file = False

    for row, line in enumerate(raw):
        line = line.removesuffix("\r")
        if old_left > 0 or new_left > 0:
            tag = line[:1]
            kind: Kind | None = None
            if tag == "\\":
                rows.append(None)  # "\ No newline at end of file"
                continue
            if (tag == " " or line == "") and old_left > 0 and new_left > 0:
                kind = " "
            elif tag == "-" and old_left > 0:
                kind = "-"
            elif tag == "+" and new_left > 0:
                kind = "+"
            if kind is not None:
                o = old_no if kind != "+" else None
                n = new_no if kind != "-" else None
                rows.append(PatchLine(row, len(files), hunks - 1, kind, o, n, line[1:]))
                if kind != "+":
                    old_no += 1
                    old_left -= 1
                if kind != "-":
                    new_no += 1
                    new_left -= 1
                continue
            old_left = new_left = 0  # truncated / malformed hunk: read it as a header row
        rows.append(None)
        if line.startswith("diff --git "):
            close_file()
            old_path, new_path = _git_paths(line[11:])
            have_file, hunks, in_header = True, 0, True
            continue
        if line.startswith("--- ") and (in_header or not have_file or hunks > 0):
            if not in_header:  # a plain unified diff: "---" starts the next file
                close_file()
                old_path = new_path = None
                have_file, hunks, in_header = True, 0, True
            old_path = _header_path(line[4:], "a/")
            continue
        if line.startswith("+++ ") and in_header:
            new_path = _header_path(line[4:], "b/")
            continue
        m = _HUNK_RE.match(line)
        if m is not None:
            if not have_file:
                have_file, hunks = True, 0
                old_path = new_path = None
            in_header = False
            hunks += 1
            old_no = int(m.group(1))
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_no = int(m.group(3))
            new_left = int(m.group(4)) if m.group(4) is not None else 1
    close_file()
    return PatchMap(tuple(files), tuple(rows))
