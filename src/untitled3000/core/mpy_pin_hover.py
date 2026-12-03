"""The hover text of a pin expression in a MicroPython file (pure, wx-free).

:func:`pin_hover` ``(analysis, board, pos)`` -> Markdown for the pin use at ``pos`` (one of
``PinAnalysis.uses``): the GPIO (number or name), what the pin can do (ADC / touch / DAC / RTC,
input only, no pull), the board's notes for it with their severity, and the other places of the
file that use the same GPIO. "" when there is no pin use at ``pos``.
"""

from __future__ import annotations

from typing import Final

from untitled3000.core.mpy_boards import Board, PinInfo
from untitled3000.core.mpy_pins import PinAnalysis, PinUse, resolve
from untitled3000.core.textpos import Pos

MAX_OTHERS: Final = 8  # "also used at" lines shown


def use_at(analysis: PinAnalysis, pos: Pos) -> PinUse | None:
    """The innermost pin use whose expression contains ``pos`` (end included)."""
    found = [u for u in analysis.uses if u.range.contains(pos)]
    if not found:
        return None
    return min(
        found,
        key=lambda u: (u.range.end.line - u.range.start.line, u.range.end.col - u.range.start.col),
    )


def capabilities(info: PinInfo) -> list[str]:
    """Short phrases for what ``info`` can do or cannot do."""
    out: list[str] = []
    if info.adc:
        out.append(f"ADC {info.adc}")
    if info.touch:
        out.append(f"touch {info.touch}")
    if info.dac:
        out.append(f"DAC {info.dac}")
    if info.rtc:
        out.append("RTC")
    if info.input_only:
        out.append("input only")
    if info.no_pull:
        out.append("no internal pull-up / pull-down")
    return out


def _use_label(use: PinUse) -> str:
    return f"line {use.line + 1} ({use.role})"


def pin_hover(analysis: PinAnalysis, board: Board, pos: Pos) -> str:
    use = use_at(analysis, pos)
    if use is None:
        return ""
    gpio = resolve(use, board)
    if gpio is None:
        return _no_gpio(use, board)
    info = board.pin(gpio)
    title = f"**GPIO {gpio}**"
    if isinstance(use.pin, str):
        title += f' (`"{use.pin}"`)'
    elif use.role == "adc.id":
        title += f" (ADC channel {use.pin})"
    lines = [f"{title} on {board.name}"]
    if info is None:
        lines.append(f"GPIO {gpio} does not exist on {board.name}.")
        return "\n\n".join(lines)
    caps = capabilities(info)
    lines.append("Pin: " + (", ".join(caps) if caps else "plain digital I/O"))
    lines.append(f"Used here as `{use.role}`" + (" (drives the pin)" if use.output else ""))
    if info.notes:
        lines.append("\n".join(f"- **{n.severity}** ({n.tag}): {n.text}" for n in info.notes))
    others = [u for u in analysis.uses if u is not use and resolve(u, board) == gpio]
    if others:
        shown = [f"- also used at {_use_label(u)}" for u in others[:MAX_OTHERS]]
        if len(others) > MAX_OTHERS:
            shown.append(f"- and {len(others) - MAX_OTHERS} more")
        lines.append("\n".join(shown))
    return "\n\n".join(lines)


def _no_gpio(use: PinUse, board: Board) -> str:
    if isinstance(use.pin, str):
        if use.pin in board.named:
            return f'**"{use.pin}"** on {board.name}: a name that is not a GPIO.'
        return f'**"{use.pin}"**: {board.name} has no pin with this name.'
    if use.role == "adc.id" and use.pin in board.adc_internal:
        return f"**ADC {use.pin}** on {board.name}: {board.adc_internal[use.pin]} (internal)."
    return f"**{use.pin}**: {board.name} has no such ADC channel."
