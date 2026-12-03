"""The data of the Pinout pane: a board's GPIO table with the pins a file uses (wx-free).

:func:`build_pinout` turns a :class:`~untitled3000.core.mpy_boards.Board`, an optional
:class:`~untitled3000.core.mpy_pins.PinAnalysis` and the board's
:class:`~untitled3000.core.mpy_board_resolve.Resolution` into one JSON-able dict (the page
only renders it and filters it client-side; docs/dev/micropython.md, "Pinout pane"). Only
data that exists is shown: capability chips come from :class:`PinInfo`, the filters offered
are the ones the board has at least one pin for.
"""

from __future__ import annotations

from typing import Any, Final

from untitled3000.core.diagnostics import Severity as DiagSeverity
from untitled3000.core.mpy_board_resolve import Resolution
from untitled3000.core.mpy_boards import BOARDS, Board, PinInfo
from untitled3000.core.mpy_pins import PinAnalysis

MODEL_TYPE: Final = "model"
FILTERS: Final = ("adc", "touch", "dac", "pwm")  # capability filter chips the page may offer
_UNSAFE: Final = ("error", "warning")

HINT_NO_FILE: Final = "Open a Python / MicroPython file to see which pins it uses."
HINT_NOT_MPY: Final = "This file does not import machine: no pin uses to show."
HINT_STALE: Final = "The file does not parse right now: showing the last result."
HINT_TRUNCATED: Final = "The file is large: only its first part was analysed."


def _caps(info: PinInfo) -> list[dict[str, str]]:
    caps: list[dict[str, str]] = []
    if info.adc:
        caps.append({"k": "adc", "t": info.adc})
    if info.touch:
        caps.append({"k": "touch", "t": info.touch})
    if info.dac:
        caps.append({"k": "dac", "t": info.dac})
    if info.rtc:
        caps.append({"k": "rtc", "t": "RTC"})
    if info.input_only:
        caps.append({"k": "input_only", "t": "input-only"})
    if info.no_pull:
        caps.append({"k": "no_pull", "t": "no pull"})
    return caps


def _has(info: PinInfo) -> list[str]:
    """The capability filters this pin matches (``pwm``: an output-capable pin without an
    error note)."""
    out = []
    if info.adc:
        out.append("adc")
    if info.touch:
        out.append("touch")
    if info.dac:
        out.append("dac")
    if not info.input_only and info.worst() != "error":
        out.append("pwm")
    return out


def _gpio_of(board: Board, pin: int | str) -> int | None:
    if isinstance(pin, int):
        return pin if pin in board.pins else None
    return board.named.get(pin)


def _sev(severity: DiagSeverity) -> str:
    return "error" if severity == DiagSeverity.ERROR else "warning"


def build_pinout(
    board: Board,
    analysis: PinAnalysis | None,
    resolution: Resolution | None,
    *,
    setting: str = "",
    file_active: bool = True,
) -> dict[str, Any]:
    """The model the page renders.

    ``analysis`` is None when there is nothing to analyse (no file, not a Python file);
    ``file_active`` says whether a Python file is the active tab (it only changes the hint).
    ``setting`` is the current ``micropython.board`` value (the picker shows it).

    Rows: ``gpio``, ``caps`` (``{k, t}``), ``notes`` (``{sev, tag, text}``), ``names`` (board
    names of the pin, e.g. ``LED``), ``uses`` (``{i, role, line, pin}``; ``i`` indexes
    ``analysis.uses``, ``line`` is 1-based), ``diags`` (``{sev, code, message, line}``), ``mark``
    (the worst diagnostic: ``error`` / ``warning`` / None), ``worst`` (the worst note), ``has``
    (capability filters matched), ``used``, ``safe`` (no error / warning note), ``free`` (safe
    and unused), ``search`` (lower-case text the text filter looks in).
    """
    by_gpio: dict[int, list[str]] = {}
    for name, gpio in board.named.items():
        if gpio is not None:
            by_gpio.setdefault(gpio, []).append(name)
    uses: dict[int, list[dict[str, Any]]] = {}
    diags: dict[int, list[dict[str, Any]]] = {}
    unmapped: list[dict[str, Any]] = []
    if analysis is not None:
        for i, use in enumerate(analysis.uses):
            chip = {"i": i, "role": use.role, "line": use.line + 1, "pin": str(use.pin)}
            gpio = _gpio_of(board, use.pin)
            if gpio is None:
                unmapped.append(chip)
            else:
                uses.setdefault(gpio, []).append(chip)
        for d in analysis.diagnostics:
            item = {
                "sev": _sev(d.severity),
                "code": d.code,
                "message": d.message,
                "line": d.range.start.line + 1,
            }
            gpio = _gpio_of(board, d.pin)
            if gpio is None:
                unmapped.append({**item, "pin": str(d.pin)})
            else:
                diags.setdefault(gpio, []).append(item)
    rows: list[dict[str, Any]] = []
    for gpio in sorted(board.pins):
        info = board.pins[gpio]
        caps = _caps(info)
        notes = [{"sev": n.severity, "tag": n.tag, "text": n.text} for n in info.notes]
        row_diags = diags.get(gpio, [])
        mark = (
            "error"
            if any(d["sev"] == "error" for d in row_diags)
            else ("warning" if row_diags else None)
        )
        worst = info.worst()
        safe = worst not in _UNSAFE
        row_uses = uses.get(gpio, [])
        names = by_gpio.get(gpio, [])
        search = " ".join(
            [f"gpio{gpio}", f"gpio {gpio}"]
            + [c["t"] for c in caps]
            + [n["tag"] for n in notes]
            + names
        ).lower()
        rows.append(
            {
                "gpio": gpio,
                "caps": caps,
                "notes": notes,
                "names": names,
                "uses": row_uses,
                "diags": row_diags,
                "mark": mark,
                "worst": worst,
                "has": _has(info),
                "used": bool(row_uses),
                "safe": safe,
                "free": safe and not row_uses,
                "search": search,
            }
        )
    available = [f for f in FILTERS if any(f in r["has"] for r in rows)]
    hint = ""
    if analysis is None:
        hint = HINT_NO_FILE if not file_active else HINT_NOT_MPY
    elif not analysis.micropython and not analysis.stale:
        hint = HINT_NOT_MPY
    elif analysis.stale:
        hint = HINT_STALE
    elif analysis.truncated:
        hint = HINT_TRUNCATED
    source = resolution.source if resolution is not None else "default"
    return {
        "type": MODEL_TYPE,
        "board": {"id": board.id, "name": board.name, "chip": board.chip},
        "source": source,
        "problem": resolution.problem if resolution is not None else "",
        "setting": setting,
        "boards": [{"id": b.id, "name": b.name} for b in BOARDS.values()],
        "filters": available,
        "file": {
            "analysed": analysis is not None and analysis.micropython,
            "stale": analysis is not None and analysis.stale,
            "hint": hint,
        },
        "rows": rows,
        "unmapped": unmapped,
        "counts": {
            "total": len(rows),
            "used": sum(1 for r in rows if r["used"]),
            "errors": sum(1 for r in rows if r["mark"] == "error"),
            "warnings": sum(1 for r in rows if r["mark"] == "warning"),
            "free": sum(1 for r in rows if r["free"]),
            "unmapped": len(unmapped),
        },
    }


def parse_command(data: Any) -> tuple[str, int | str] | None:
    """Validate a message from the page: ``("jump", <use index>)`` or ``("board", <id>)``
    (``""`` = detect again); None for anything else (never trust the page)."""
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == "jump":
        use = data.get("use")
        if isinstance(use, int) and not isinstance(use, bool) and use >= 0:
            return ("jump", use)
    elif kind == "board":
        board = data.get("board")
        if isinstance(board, str) and (board == "" or board in BOARDS):
            return ("board", board)
    return None
