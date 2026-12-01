"""Plugin diagnostics, margin markers and region markers (Plugin API 1.3.0): the pure rules.

A plugin reports problems with ``ctx.diagnostics(name).set(target, [api.Diagnostic(…)])``
and marks lines with ``view.set_margin_markers`` / ``view.set_region_markers``; the editor
shows the diagnostics exactly like a language server's (``ui/plugins/diagnostics.py``) and
the markers in a gutter column of their own (``ui/plugins/margins.py``). What can be
decided without a window lives here:

* **Checks** — :func:`check_collection_name`, :func:`check_diagnostic`,
  :func:`check_margin_marker`, :func:`check_region_marker`, :func:`check_color`: the
  arguments a plugin passes, validated (``TypeError`` for a wrong type, ``ValueError`` for
  a wrong value) and normalised into the frozen records :class:`DiagItem`,
  :class:`MarginMark`, :class:`RegionMark`.
* **Spans** — :func:`diagnostic_spans`: a plugin speaks *character* offsets into the text
  (or a whole ``line``), the diagnostics store UTF-8 ``(line, byte column)`` spans. A
  whole-line diagnostic covers the line from its first non-blank character; without the
  text (a file that is not open) it covers ``(line, 0)`` … :data:`LINE_END` (clamped to the
  line end where it is shown).
* **Shifting** — :func:`shift_line` / :func:`shift_lines` / :func:`shift_region`: the
  markers' lines after an edit (:class:`LineEdit`), with the semantics of Scintilla's own
  per-line data (margin text, annotations) so that what the editor shows and the model
  agree: a line keeps its marker while its line break survives; text inserted at the very
  start of a line pushes the line (and its marker) down; deleting a line break drops the
  marker of that line and the next line's marker moves up into it. A region grows with
  lines inserted inside it or at its end and goes away when every one of its lines was
  deleted.
* **Layout** — :func:`margin_cells` (what the gutter column shows per line: the markers'
  texts of every plugin and key, region bands, tooltips) and :func:`separator_rows` (the
  full-width rule rows of ``"separator"`` / ``"box"`` regions, below the line above the
  region).
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

SEVERITIES: dict[str, int] = {"error": 1, "warning": 2, "info": 3, "hint": 4}
"""API severity → LSP ``DiagnosticSeverity`` (``core.diagnostics.Severity``)."""

MARGIN_ICONS: dict[str, str] = {
    "dot": "●",
    "circle": "○",
    "square": "■",
    "diamond": "◆",
    "play": "▶",
    "check": "✓",
    "cross": "✕",
    "warning": "⚠",
    "info": "ℹ",  # noqa: RUF001 - the information sign, not an i
    "star": "★",
    "arrow": "→",
    "refresh": "↻",
}
"""The icons a margin marker may show (drawn as these characters in the marker's colour)."""

REGION_STYLES: tuple[str, ...] = ("band", "box", "separator")
MAX_MARGIN_TEXT = 3  # characters of a margin marker's text
LINE_END = 1 << 30  # a column past every line end (clamped to the line end when shown)

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
_EOL = re.compile(r"\r\n|\r|\n")


# -- checks --------------------------------------------------------------------------------------
def _type_name(value: object) -> str:
    return type(value).__name__


def _int(what: str, value: object, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int, not {_type_name(value)}")
    if value < minimum:
        raise ValueError(f"{what} must be >= {minimum}, not {value}")
    return value


def _opt_str(what: str, value: object, *, empty: bool = True) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str or None, not {_type_name(value)}")
    if not empty and not value.strip():
        raise ValueError(f"{what} is empty")
    return value


def check_collection_name(name: object) -> str:
    """A diagnostic collection's name: letters, digits, ``_``, ``.``, ``-`` (``"pylint"``)."""
    if not isinstance(name, str):
        raise TypeError(f"a collection name must be a str, not {_type_name(name)}")
    if _NAME.fullmatch(name) is None:
        raise ValueError(f"collection name {name!r}: use letters, digits, '_', '.' and '-'")
    return name


def check_key(key: object) -> str:
    """A marker key (any non-empty str, like the keys of ``View.highlight``)."""
    if not isinstance(key, str):
        raise TypeError(f"a marker key must be a str, not {_type_name(key)}")
    if not key:
        raise ValueError("a marker key is empty")
    return key


def check_color(value: object, what: str = "color") -> str | None:
    """``"#rgb"`` / ``"#rrggbb"`` → ``"#rrggbb"`` (lower case); None stays None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str like '#e5c07b', not {_type_name(value)}")
    if _COLOR.fullmatch(value) is None:
        raise ValueError(f"{what} {value!r}: use '#rrggbb' or '#rgb'")
    hexes = value[1:].lower()
    if len(hexes) == 3:
        hexes = "".join(c * 2 for c in hexes)
    return "#" + hexes


@dataclass(frozen=True, slots=True)
class DiagItem:
    """A plugin's diagnostic, checked: ``severity`` as an LSP number (1 error … 4 hint),
    ``region`` as character offsets ``(begin, end)`` or ``line`` (0-based) — one of them."""

    message: str
    severity: int
    region: tuple[int, int] | None = None
    line: int | None = None
    source: str | None = None
    code: str | int | None = None


def check_diagnostic(
    message: object,
    severity: object = "error",
    region: tuple[object, object] | None = None,
    line: object = None,
    source: object = None,
    code: object = None,
) -> DiagItem:
    """Validate one diagnostic (``region`` already as a pair of offsets)."""
    if not isinstance(message, str):
        raise TypeError(f"a diagnostic's message must be a str, not {_type_name(message)}")
    if not isinstance(severity, str):
        raise TypeError(f"severity must be a str, not {_type_name(severity)}")
    if severity not in SEVERITIES:
        raise ValueError(f"severity {severity!r}: one of {', '.join(SEVERITIES)}")
    if (region is None) == (line is None):
        raise ValueError("a diagnostic needs a region or a line (one of them)")
    span: tuple[int, int] | None = None
    if region is not None:
        a, b = (_int("a region's offset", v) for v in region)
        span = (min(a, b), max(a, b))
    ln = _int("line", line) if line is not None else None
    if code is not None and (isinstance(code, bool) or not isinstance(code, str | int)):
        raise TypeError(f"code must be a str, an int or None, not {_type_name(code)}")
    return DiagItem(
        message,
        SEVERITIES[severity],
        span,
        ln,
        _opt_str("source", source),
        code,  # pyright: ignore[reportArgumentType]
    )


@dataclass(frozen=True, slots=True)
class MarginMark:
    """A margin marker, checked: ``text`` is what the gutter shows (the icon's character for
    an icon)."""

    text: str
    color: str | None = None
    tooltip: str | None = None
    command: str | None = None
    args: Mapping[str, Any] | None = None


def check_margin_marker(
    text: object = None,
    icon: object = None,
    color: object = None,
    tooltip: object = None,
    command: object = None,
    args: object = None,
) -> MarginMark:
    """Validate one margin marker: ``text`` (1 to :data:`MAX_MARGIN_TEXT` characters) or
    ``icon`` (a name of :data:`MARGIN_ICONS`) — one of them; ``args`` only with a
    ``command``."""
    if (text is None) == (icon is None):
        raise ValueError("a margin marker needs a text or an icon (one of them)")
    if text is not None:
        if not isinstance(text, str):
            raise TypeError(f"a margin marker's text must be a str, not {_type_name(text)}")
        if not text.strip() or len(text) > MAX_MARGIN_TEXT:
            raise ValueError(
                f"a margin marker's text has 1 to {MAX_MARGIN_TEXT} characters, not {text!r}"
            )
        if any(not c.isprintable() for c in text):
            raise ValueError(f"a margin marker's text {text!r} has a control character")
        shown = text
    else:
        if not isinstance(icon, str):
            raise TypeError(f"icon must be a str, not {_type_name(icon)}")
        if icon not in MARGIN_ICONS:
            raise ValueError(f"unknown icon {icon!r} (one of {', '.join(MARGIN_ICONS)})")
        shown = MARGIN_ICONS[icon]
    cmd = _opt_str("command", command, empty=False)
    if args is not None:
        if cmd is None:
            raise ValueError("args need a command")
        if not isinstance(args, Mapping) or not all(isinstance(k, str) for k in args):
            raise TypeError("args must be a dict with str keys")
        args = dict(args)
    return MarginMark(
        shown,
        check_color(color),
        _opt_str("tooltip", tooltip),
        cmd,
        args,  # pyright: ignore[reportArgumentType]
    )


@dataclass(frozen=True, slots=True)
class RegionMark:
    """A region marker, checked: lines ``start`` … ``end`` (0-based, inclusive)."""

    start: int
    end: int
    style: str = "band"
    color: str | None = None
    label: str | None = None


def check_region_marker(
    start_line: object,
    end_line: object,
    style: object = "band",
    color: object = None,
    label: object = None,
) -> RegionMark:
    """Validate one region marker (``start_line`` <= ``end_line``)."""
    start = _int("start_line", start_line)
    end = _int("end_line", end_line)
    if end < start:
        raise ValueError(f"end_line {end} is before start_line {start}")
    if not isinstance(style, str):
        raise TypeError(f"style must be a str, not {_type_name(style)}")
    if style not in REGION_STYLES:
        raise ValueError(f"region style {style!r}: one of {', '.join(REGION_STYLES)}")
    lab = _opt_str("label", label)
    if lab is not None and ("\n" in lab or "\r" in lab):
        raise ValueError("a region's label is one line")
    return RegionMark(start, end, style, check_color(color), lab or None)


def check_line(line: object) -> int:
    """A marker's line (a key of ``set_margin_markers``)."""
    return _int("a marker's line", line)


# -- spans ---------------------------------------------------------------------------------------
type Span4 = tuple[int, int, int, int]
"""``(start line, start byte column, end line, end byte column)``."""


class _Lines:
    """Line starts of a text in characters (``\\r\\n``, ``\\r``, ``\\n`` break lines)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.starts = [0] + [m.end() for m in _EOL.finditer(text)]
        self.ends = [m.start() for m in _EOL.finditer(text)] + [len(text)]

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset) - 1

    def col_utf8(self, line: int, offset: int) -> int:
        return len(self.text[self.starts[line] : offset].encode("utf-8"))

    def pos(self, offset: int) -> tuple[int, int]:
        offset = max(0, min(offset, len(self.text)))
        line = self.line_of(offset)
        return line, self.col_utf8(line, min(offset, self.ends[line]))


def diagnostic_spans(text: str | None, items: Sequence[DiagItem]) -> list[Span4]:
    """The UTF-8 spans of ``items`` in ``text``. Offsets past the end are clamped; a
    whole-line item covers its line from the first non-blank character (an empty or blank
    line: the line). Without ``text`` only whole-line items can be placed: they span
    ``(line, 0)`` … ``(line, LINE_END)``; a region item raises ``ValueError``."""
    lines = _Lines(text) if text is not None else None
    out: list[Span4] = []
    for it in items:
        if it.region is not None:
            if lines is None:
                raise ValueError("a region needs the text")
            sl, sc = lines.pos(it.region[0])
            el, ec = lines.pos(it.region[1])
            out.append((sl, sc, el, ec))
            continue
        ln = it.line if it.line is not None else 0
        if lines is None:
            out.append((ln, 0, ln, LINE_END))
            continue
        ln = min(ln, len(lines.starts) - 1)
        start, end = lines.starts[ln], lines.ends[ln]
        body = text[start:end] if text is not None else ""
        indent = len(body) - len(body.lstrip())
        first = start + (indent if indent < len(body) else 0)
        out.append((ln, lines.col_utf8(ln, first), ln, lines.col_utf8(ln, end)))
    return out


# -- shifting with edits -------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LineEdit:
    """A text change, in lines: ``"insert"`` — ``lines`` line breaks inserted at ``(line,
    col)``; ``"delete"`` — text deleted from ``(line, col)`` on, ``lines`` line breaks with
    it. ``col`` is only compared with 0 (any unit)."""

    kind: Literal["insert", "delete"]
    line: int
    col: int
    lines: int


def shift_line(m: int, edit: LineEdit) -> int | None:
    """Line ``m``'s marker after ``edit`` (None: its line break was deleted)."""
    n, at = edit.lines, edit.line
    if n <= 0 or m < at:
        return m
    if edit.kind == "insert":
        if m == at and edit.col > 0:
            return m
        return m + n
    if m < at + n:
        return None
    return m - n


def shift_lines[T](marks: Mapping[int, T], edit: LineEdit) -> dict[int, T]:
    """Every marker of ``marks`` (line → marker) after ``edit``; dropped ones are left out."""
    if edit.lines <= 0 or not marks or max(marks) < edit.line:
        return marks if isinstance(marks, dict) else dict(marks)  # nothing at or after the edit
    out: dict[int, T] = {}
    for m, v in marks.items():
        new = shift_line(m, edit)
        if new is not None:
            out[new] = v
    return out


def shift_region(start: int, end: int, edit: LineEdit) -> tuple[int, int] | None:
    """Lines ``start`` … ``end`` after ``edit``: lines inserted inside the region or after
    the start of its last line join it; None when every line of it was deleted."""
    n, at = edit.lines, edit.line
    if n <= 0 or end < at:
        return start, end
    if edit.kind == "insert":
        new_start = start if start < at or (start == at and edit.col > 0) else start + n
        return new_start, end + n
    stop = at + n  # lines at .. stop-1 lost their line break
    if (start > at or (start == at and edit.col == 0)) and end < stop:
        return None  # every line of the region is gone
    new_start = start if start < at else (at if start < stop else start - n)
    # the last line lost its line break: the line the deletion started on stays (col > 0)
    new_end = end - n if end >= stop else (at if edit.col > 0 else at - 1)
    return new_start, new_end


def shift_regions[R: RegionMark](regions: Iterable[R], edit: LineEdit) -> list[R]:
    """Every region of ``regions`` after ``edit``; deleted ones are left out."""
    from dataclasses import replace

    out: list[R] = []
    for r in regions:
        new = shift_region(r.start, r.end, edit)
        if new is not None:
            out.append(r if new == (r.start, r.end) else replace(r, start=new[0], end=new[1]))
    return out


# -- layout --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Cell:
    """One line of the gutter column: the ``marks`` of every plugin and key (owner order),
    the ``band`` (a band / box region on this line: its colour, ``""`` = the default
    colour, None = no band) and the ``labels`` of the regions on it."""

    marks: tuple[MarginMark, ...] = ()
    band: str | None = None
    labels: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """What the column shows (the markers' texts, one space apart)."""
        return " ".join(m.text for m in self.marks)

    @property
    def tooltip(self) -> str:
        """Every marker's tooltip, then the regions' labels — one per line."""
        tips = [m.tooltip for m in self.marks if m.tooltip]
        return "\n".join([*tips, *self.labels])


def margin_cells[O: Hashable](
    marks: Mapping[O, Mapping[int, MarginMark]],
    regions: Mapping[O, Sequence[RegionMark]],
    *,
    order: Sequence[O] | None = None,
    last_line: int,
) -> dict[int, Cell]:
    """The gutter column, line → :class:`Cell`. ``marks`` / ``regions``: per owner (a
    ``(plugin, key)``), shown in ``order`` (default: sorted owners). On a line several
    bands share, the first owner's colour wins. Separators have no cells (their label is
    in their rule row). ``last_line`` (required): regions are cut to lines 0 ... ``last_line``
    (a region of lines 0 ... 10**12 must not make a cell per line, W-25); marks beyond it are
    dropped too."""
    owners = list(order) if order is not None else sorted({*marks, *regions}, key=repr)
    acc: dict[int, tuple[list[MarginMark], str | None, list[str]]] = {}

    def cell(line: int) -> tuple[list[MarginMark], str | None, list[str]]:
        c = acc.get(line)
        if c is None:
            c = acc[line] = ([], None, [])
        return c

    for owner in owners:
        for line, mark in sorted((marks.get(owner) or {}).items()):
            if line <= last_line:
                cell(line)[0].append(mark)
        for r in regions.get(owner) or ():
            if r.style == "separator":
                continue
            lo, hi = r.start, r.end
            lo, hi = max(lo, 0), min(hi, last_line)
            for line in range(lo, hi + 1):
                ms, band, labels = cell(line)
                if band is None:
                    acc[line] = (ms, r.color or "", labels)
                if r.label and line == r.start:
                    labels.append(r.label)
    return {ln: Cell(tuple(ms), band, tuple(lab)) for ln, (ms, band, lab) in sorted(acc.items())}


@dataclass(frozen=True, slots=True)
class RuleRow:
    """A full-width rule row below ``line``: ``label`` (may be empty), ``color`` (None =
    the default colour)."""

    label: str
    color: str | None


def separator_rows[O: Hashable](
    regions: Mapping[O, Sequence[RegionMark]],
    *,
    order: Sequence[O] | None = None,
) -> dict[int, list[RuleRow]]:
    """The rule rows of the regions, line → rows below it: a ``"separator"`` region gets
    one above its first line (below the line before; none for a region starting at line
    0), a ``"box"`` one above and one below its last line (the label in the upper one).
    The same row twice on a line is shown once."""
    owners = list(order) if order is not None else sorted(regions, key=repr)
    out: dict[int, list[RuleRow]] = {}

    def add(line: int, row: RuleRow) -> None:
        if line < 0:
            return
        rows = out.setdefault(line, [])
        if row not in rows:
            rows.append(row)

    for owner in owners:
        for r in regions.get(owner) or ():
            if r.style == "band":
                continue
            add(r.start - 1, RuleRow(r.label or "", r.color))
            if r.style == "box":
                add(r.end, RuleRow("", r.color))
    return dict(sorted(out.items()))
