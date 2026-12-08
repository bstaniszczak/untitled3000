"""Pure rules of the diff view's host (``ui/diffview``, ``docs/dev/diffview.md``) — no wx.

* :func:`tab_title` — ``DIFF: <name>`` plus the source's suffix (`` (staged)``, a short
  commit id, ``main…feature``);
* :func:`open_line` — where *Open in Editor* goes for a row of either side (an old-side line
  maps to the nearest line of the new side);
* :func:`selection_for` / :func:`hunk_at_row` / :func:`rows_of` — page requests (rows, a
  hunk) → a :func:`untitled3000.core.gitdiff.build_patch` selection;
* :func:`stageable` / :func:`without_staging` — whole-file actions only for binary,
  renamed / copied and mode-changed files, and for computed documents;
* :func:`style_runs_by_line` / :func:`runs_for_rows` — Scintilla's per-byte styles of a
  whole text → each line's UTF-16 style runs → the runs of each document row;
* :func:`diff_theme_vars` — the page's ``--diff-*`` colours from the theme keys
  (``diff_added_background`` …), derived from ``git_added`` / ``git_deleted`` over
  ``background`` when a theme lacks them.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal

from untitled3000.core.diffdoc import DiffDocument
from untitled3000.core.gitdiff import FileDiff
from untitled3000.core.textoffsets import Run, utf8_runs_to_utf16

type Side = Literal["old", "new"]
type Selection = dict[int, Collection[int] | None]

#: Lines longer than this get no syntax runs (the page cuts very long lines anyway).
MAX_STYLED_LINE = 2000
#: The ``op`` values of stage requests and their past tense (status messages).
STAGE_OPS = {"stage": "Staged", "unstage": "Unstaged", "discard": "Discarded"}
#: Row operations: a source takes hunks / rows over into the file's buffer (``apply_rows``,
#: ``caps[op]``): op → (menu verb, busy text, past tense). A source family that needs
#: another verb adds it here and to ``sources.CAP_NAMES`` (and gives the page a button for
#: it). ``keep`` / ``undo`` are the agent review's Accept / Revert (``ui/diffview/agent.py``;
#: not ``accept`` / ``revert``, so that no source's own extra op can shadow them).
ROW_OPS = {
    "restore": ("Restore", "Restoring…", "Restored"),
    "keep": ("Accept", "Accepting…", "Accepted"),
    "undo": ("Revert", "Reverting…", "Reverted"),
}

_EOL = re.compile(r"\r\n|\r|\n")
_SAME_BYTES = re.compile(rb"(.)\1*", re.DOTALL)


# -- titles --------------------------------------------------------------------------------------
def base_name(path: str) -> str:
    """The last component of a repository path (``/`` separated)."""
    return path.rstrip("/").rsplit("/", 1)[-1] or path


def tab_title(path: str, suffix: str = "") -> str:
    """``DIFF: a.py``, ``DIFF: a.py (staged)``, ``DIFF: a.py (abc1234)`` …"""
    return f"DIFF: {base_name(path)}{f' ({suffix})' if suffix else ''}"


def short_oid(oid: str) -> str:
    return oid[:7]


def range_label(base: str, head: str) -> str:
    """``main…feature`` (three dots: the changes of ``head`` since it left ``base``)."""
    return f"{base}…{head}"


# -- rows ----------------------------------------------------------------------------------------
def rows_of(value: Any, n: int) -> list[int] | None:
    """The ``rows`` of a page request: ints, each a row of the document (``n`` rows).
    None when the value is not a list of valid rows (or empty)."""
    if not isinstance(value, list) or not value:
        return None
    out: list[int] = []
    for r in value:
        if isinstance(r, bool) or not isinstance(r, int) or not 0 <= r < n:
            return None
        out.append(r)
    return out


def range_rows(value: Any, n: int) -> list[int] | None:
    """A ``selection`` message's ``[first, last]`` → every row in between."""
    if not isinstance(value, list) or len(value) != 2:
        return None
    a, b = value
    if any(isinstance(x, bool) or not isinstance(x, int) for x in (a, b)):
        return None
    lo, hi = min(a, b), max(a, b)
    if lo < 0 or hi >= n:
        return None
    return list(range(lo, hi + 1))


def hunk_at_row(doc: DiffDocument, row: int) -> int | None:
    """The document hunk showing ``row`` (None: outside every hunk)."""
    if not 0 <= row < len(doc.rows):
        return None
    h = doc.rows[row].hunk
    if h is not None:
        return h
    for i, dh in enumerate(doc.hunks):
        if dh.first <= row <= dh.last:
            return i
    return None


def selection_for(
    doc: DiffDocument, *, rows: Iterable[int] | None = None, hunk: int | None = None
) -> Selection | None:
    """The ``build_patch`` selection of a stage request: the ``+``/``-`` lines of ``rows``
    or the whole document hunk ``hunk``. None: nothing stageable there (computed hunks,
    context only, an unknown hunk)."""
    if rows is not None:
        selected: Selection = dict(doc.lines_in(rows))
        return selected or None
    if hunk is None or not 0 <= hunk < len(doc.hunks):
        return None
    src = doc.hunks[hunk].source
    return {src: None} if src is not None else None


def rows_text(doc: DiffDocument, rows: Iterable[int]) -> str:
    """The text of ``rows`` (gap rows skipped), one line each — *Copy* of the host menu."""
    out = [doc.rows[r].text for r in rows if 0 <= r < len(doc.rows) and doc.rows[r].kind != "gap"]
    return "\n".join(out)


def open_line(doc: DiffDocument, side: Side, line: int) -> int | None:
    """The 1-based line of the **new** side that *Open in Editor* goes to for ``line`` of
    ``side``: the same line on the new side; an old-side line maps to its context row's new
    number, to the added line it is paired with in its change block, else to the nearest
    new line after it (before it at the end of the file). None: the document has no new
    lines at all."""
    if side == "new":
        return line
    r = doc.row_of("old", line)
    if r is None:
        return _nearest_by_number(doc, line)
    row = doc.rows[r]
    if row.new is not None:
        return row.new
    for left, right in doc.split:
        if left == r and right >= 0 and doc.rows[right].new is not None:
            return doc.rows[right].new
    for k in range(r + 1, len(doc.rows)):
        if doc.rows[k].new is not None:
            return doc.rows[k].new
    for k in range(r - 1, -1, -1):
        nk = doc.rows[k].new
        if nk is not None:
            return nk
    return None


def _nearest_by_number(doc: DiffDocument, line: int) -> int | None:
    """An old line not in the document (a gap): shifted like the nearest row before it."""
    best: tuple[int, int] | None = None
    for row in doc.rows:
        if row.old is not None and row.new is not None and row.old <= line:
            best = (row.old, row.new)
    if best is None:
        return line if any(r.new is not None for r in doc.rows) else None
    return best[1] + (line - best[0])


def utf16_to_utf8_column(text: str, column: int) -> int:
    """A UTF-16 code-unit column of ``text`` (the page's offsets) → the UTF-8 byte column
    the editor's positions use; clamped to the line."""
    if column <= 0:
        return 0
    if text.isascii():
        return min(column, len(text))
    units = 0
    out = 0
    for ch in text:
        if units >= column:
            break
        o = ord(ch)
        units += 2 if o >= 0x10000 else 1
        out += 1 if o < 0x80 else 2 if o < 0x800 else 3 if o < 0x10000 else 4
    return out


# -- staging -------------------------------------------------------------------------------------
def stageable(fd: FileDiff | None) -> bool:
    """Hunks / lines of ``fd`` can be staged one by one: a text diff that hunk patches can
    express (no rename / copy, no mode change — those are whole-file actions)."""
    return (
        fd is not None
        and not fd.binary
        and fd.status not in ("renamed", "copied")
        and not fd.mode_changed
        and bool(fd.hunks)
    )


def without_staging(doc: DiffDocument) -> DiffDocument:
    """``doc`` with every hunk marked not stageable (``source=None``)."""
    if all(h.source is None for h in doc.hunks):
        return doc
    return replace(doc, hunks=tuple(replace(h, source=None) for h in doc.hunks))


def discard_question(
    path: str, *, whole: bool, untracked: bool = False, lines: bool = False
) -> str:
    """The confirmation asked before a discard."""
    name = base_name(path)
    if whole and untracked:
        return f"DELETE the untracked file {name} from disk?"
    if whole:
        return f"Discard the changes in {name}? This cannot be undone."
    return f"Discard the selected {'lines' if lines else 'hunk'} in {name}? This cannot be undone."


def mode_label(fd: FileDiff | None) -> str | None:
    """``100644 → 100755`` for a mode change, else None."""
    if fd is None or not fd.mode_changed:
        return None
    return f"{fd.old_mode} → {fd.new_mode}"


# -- syntax runs ---------------------------------------------------------------------------------
def _lines(text: str) -> list[tuple[str, int]]:
    """``(line, terminator length in bytes)`` like ``core.diffdoc`` splits lines."""
    out: list[tuple[str, int]] = []
    pos = 0
    for m in _EOL.finditer(text):
        out.append((text[pos : m.start()], m.end() - m.start()))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], 0))
    return out


def style_runs_by_line(
    text: str,
    styles: bytes,
    table: Mapping[int, int | None],
    *,
    max_line: int = MAX_STYLED_LINE,
) -> list[list[Run] | None]:
    """Each line's UTF-16 runs ``(start, length, style)`` of a styled text.

    ``styles``: the Scintilla style of every UTF-8 byte of ``text`` (the odd bytes of
    ``GetStyledText``). ``table`` maps a Scintilla style to the page's style index; a style
    mapped to None (or missing) is plain text and gets no run. A line longer than
    ``max_line`` characters gets None. When ``styles`` does not cover ``text`` (another
    text was styled) every line gets None."""
    lines = _lines(text)
    total = sum(len(s.encode("utf-8", "surrogatepass")) + e for s, e in lines)
    if total != len(styles):
        return [None] * len(lines)
    out: list[list[Run] | None] = []
    pos = 0
    for line, eol in lines:
        raw = line.encode("utf-8", "surrogatepass")
        end = pos + len(raw)
        if len(line) > max_line:
            out.append(None)
        else:
            seg = styles[pos:end]
            runs: list[tuple[int, int, int]] = []
            for m in _SAME_BYTES.finditer(seg):
                idx = table.get(seg[m.start()])
                if idx is not None:
                    runs.append((m.start(), m.end() - m.start(), idx))
            out.append(utf8_runs_to_utf16(line, runs) if runs else [])
        pos = end + eol
    return out


def runs_for_rows(
    doc: DiffDocument,
    old_runs: Sequence[list[Run] | None] | None,
    new_runs: Sequence[list[Run] | None] | None,
) -> dict[int, list[Run]]:
    """Row → style runs: removed rows take the old text's line, the others the new
    text's (context rows show the new side's text)."""
    out: dict[int, list[Run]] = {}
    for i, row in enumerate(doc.rows):
        if row.kind == "-":
            src, n = old_runs, row.old
        else:
            src, n = new_runs, row.new
        if src is None or n is None or not 0 < n <= len(src):
            continue
        runs = src[n - 1]
        if runs:
            out[i] = runs
    return out


def apply_runs(wire: dict[str, Any], runs: Mapping[int, Sequence[Sequence[int]]]) -> None:
    """Put style runs into a ``to_wire()`` document in place (row field 6)."""
    rows = wire.get("rows") or []
    for r, rr in runs.items():
        if 0 <= r < len(rows) and rows[r][0] != "gap":
            rows[r][6] = [list(x) for x in rr]


def runs_message(runs: Mapping[int, Sequence[Sequence[int]]]) -> list[list[Any]]:
    """The ``runs`` of a ``styles`` message: ``[[row, [[start, length, style], …]], …]``."""
    return [[r, [list(x) for x in rr]] for r, rr in sorted(runs.items())]


# -- theme ---------------------------------------------------------------------------------------
#: theme key → (page variable, derived from, alpha over ``background`` (0-1))
DIFF_THEME_KEYS: dict[str, tuple[str, str, float]] = {
    "diff_added_background": ("--diff-added-bg", "git_added", 0.15),
    "diff_removed_background": ("--diff-removed-bg", "git_deleted", 0.15),
    "diff_added_word": ("--diff-added-word", "git_added", 0.35),
    "diff_removed_word": ("--diff-removed-word", "git_deleted", 0.35),
    "diff_filler": ("--diff-filler", "foreground", 0.05),
    "diff_hunk_background": ("--diff-hunk-bg", "palette_match", 0.10),
}
#: optional keys: sent only when the theme sets them (the page derives them otherwise)
DIFF_OPTIONAL_KEYS: dict[str, str] = {
    "diff_added_gutter": "--diff-added-gutter",
    "diff_removed_gutter": "--diff-removed-gutter",
    "diff_selection": "--diff-selection",
}
_DEFAULT_BASE = {  # when the theme lacks the key a fallback is derived from
    "git_added": ("#2ea043", "#1a7f37"),
    "git_deleted": ("#f85149", "#cf222e"),
    "foreground": ("#d4d4d4", "#1f2328"),
    "palette_match": ("#4fa6ff", "#0969da"),
    "background": ("#1e1f22", "#ffffff"),
}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")


def blend(top: str, bottom: str, alpha: float) -> str:
    """``top`` at opacity ``alpha`` over ``bottom`` (``#rrggbb``; an 8-digit colour's own
    alpha multiplies ``alpha``) → ``#rrggbb``."""
    a = alpha
    if len(top) == 9:
        a *= int(top[7:9], 16) / 255
    out = []
    for i in (1, 3, 5):
        t, b = int(top[i : i + 2], 16), int(bottom[i : i + 2], 16)
        out.append(round(t * a + b * (1 - a)))
    return "#" + "".join(f"{c:02x}" for c in out)


def diff_theme_vars(ui: Mapping[str, str], dark: bool) -> dict[str, str]:
    """``--diff-*`` CSS variables for the page from a theme's ``ui`` keys."""

    def base(key: str) -> str:
        v = ui.get(key)
        if isinstance(v, str) and _HEX.match(v):
            return v
        d, light = _DEFAULT_BASE[key]
        return d if dark else light

    bg = base("background")[:7]
    out: dict[str, str] = {}
    for key, (var, src, alpha) in DIFF_THEME_KEYS.items():
        v = ui.get(key)
        out[var] = v if isinstance(v, str) and _HEX.match(v) else blend(base(src), bg, alpha)
    for key, var in DIFF_OPTIONAL_KEYS.items():
        v = ui.get(key)
        if isinstance(v, str) and _HEX.match(v):
            out[var] = v
    return out
