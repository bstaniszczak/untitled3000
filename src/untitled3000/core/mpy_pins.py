"""Pin checks for MicroPython files: where a file uses GPIOs and what is wrong on a board.

The text is read with ``ast`` only - no code runs. A pin is a number, a name bound once to a
number or string at the module's top level (``LED = 2``), a string the board knows
(``Pin("LED")``) or a nested ``Pin(...)``. Calls are recognised by name, with or without a
module (``Pin``, ``machine.Pin``): ``Pin``, ``Signal``, ``ADC``, ``TouchPad``, ``DAC``,
``PWM``, ``I2C`` / ``SoftI2C``, ``SPI`` / ``SoftSPI``, ``UART``, ``I2S``, ``NeoPixel``,
``OneWire``, ``DHT11`` / ``DHT22``. A pin computed at run time is skipped. Only files that
import ``machine`` are analysed.

* :func:`analyze_pins` ``(text, board, previous=None)`` -> :class:`PinAnalysis`. While the
  text does not parse the ``previous`` result is kept (``stale=True``) - re-checked against
  ``board`` when the board changed meanwhile - so squiggles do not vanish mid-typing.
* Positions follow the diagnostics model: 0-based line, **UTF-8 byte** columns in ``range``
  (what Scintilla and :class:`~untitled3000.core.diagnostics.Diagnostic` use), the same
  places as **character** (code point) columns in ``char_range``.
* Name resolution is deliberately simple: only names assigned once at module level to a
  literal count (a name assigned twice with different values, or rebound with ``+=``, is
  skipped); no scopes, no conditional rebinds, no ``from config import PIN``, no arithmetic.
* Parsing is not incremental and costs time and memory before any cap applies (about 2 s and
  500 MB for a dense 1 MB file), so texts over :data:`MAX_CHARS` are not parsed, and callers
  run :func:`analyze_pins` off the GUI thread.
* Work is bounded in AST nodes (:data:`MAX_NODES`), not time: a bigger file is analysed up to
  the cap (the start of the file first) and flagged ``truncated``.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from untitled3000.core.diagnostics import Diagnostic
from untitled3000.core.diagnostics import Severity as DiagSeverity
from untitled3000.core.mpy_boards import Board, PinInfo
from untitled3000.core.positions import LineColumns, split_lines
from untitled3000.core.textpos import Pos, Span

SOURCE: Final = "micropython"

MAX_NODES: Final = 400_000
MAX_CHARS: Final = 1_000_000  # bigger texts are not parsed at all

# keyword arguments of the bus constructors -> whether the pin drives a signal
BUS_PINS: Final = {
    "scl": True, "sda": True, "sck": True, "mosi": True, "miso": False, "tx": True,
    "rx": False, "cs": True, "rts": True, "cts": False, "ws": True, "sd": False,
}  # fmt: skip
BUSES: Final = {
    "I2C": "i2c", "SoftI2C": "i2c", "SPI": "spi", "SoftSPI": "spi", "UART": "uart",
    "I2S": "i2s",
}  # fmt: skip
WRAPPERS: Final = {  # call -> (role, the pin drives a signal)
    "Signal": ("pin", None), "ADC": ("adc", False), "TouchPad": ("touch", False),
    "DAC": ("dac", True), "PWM": ("pwm", True), "NeoPixel": ("neopixel", True),
    "OneWire": ("onewire", True), "DHT11": ("dht", True), "DHT22": ("dht", True),
}  # fmt: skip
OUT_MODES: Final = {"OUT", "OPEN_DRAIN"}
PULLS: Final = {"PULL_UP", "PULL_DOWN"}
RADIO_MODULES: Final = {"network", "espnow"}  # Wi-Fi: ADC2 conflicts; Bluetooth: no


@dataclass(frozen=True, slots=True)
class PinUse:
    pin: int | str  # a GPIO, or a name such as "LED"
    role: str  # pin, adc, adc.id, touch, dac, pwm, i2c.scl, uart.tx ...
    output: bool | None  # drives the pin (None: not known)
    pull: bool
    range: Span  # the pin expression, UTF-8 byte columns
    char_range: Span  # the same, character columns

    @property
    def line(self) -> int:
        return self.range.start.line


@dataclass(frozen=True, slots=True)
class PinDiagnostic:
    range: Span  # UTF-8 byte columns
    char_range: Span  # character columns
    severity: DiagSeverity  # ERROR or WARNING
    message: str
    pin: int | str
    code: str  # flash, input-only, no-adc, strap, uart0, usb, psram, duplicate ...

    def to_diagnostic(self) -> Diagnostic:
        return Diagnostic(self.range, self.message, self.severity, source=SOURCE, code=self.code)


@dataclass(frozen=True, slots=True)
class PinAnalysis:
    board_id: str
    uses: tuple[PinUse, ...] = ()
    diagnostics: tuple[PinDiagnostic, ...] = ()
    wifi: bool = False  # the file imports network / espnow (Wi-Fi)
    micropython: bool = False  # the file imports machine
    stale: bool = False  # the text did not parse: this is the previous result
    truncated: bool = False  # the node cap was hit


def analyze_pins(text: str, board: Board, previous: PinAnalysis | None = None) -> PinAnalysis:
    """Pin uses of ``text`` checked against ``board``; see the module docstring."""
    tree = _parse(text) if len(text) <= MAX_CHARS else None
    if tree is None:
        if previous is None:
            return PinAnalysis(board.id, stale=True)
        if previous.board_id == board.id:
            return PinAnalysis(
                board.id,
                previous.uses,
                previous.diagnostics,
                previous.wifi,
                previous.micropython,
                stale=True,
                truncated=previous.truncated,
            )
        diags = check_uses(previous.uses, board, previous.wifi)
        return PinAnalysis(
            board.id,
            previous.uses,
            diags,
            previous.wifi,
            previous.micropython,
            stale=True,
            truncated=previous.truncated,
        )
    scan = _Scan(tree)
    truncated = scan.truncated
    if not scan.micropython:
        return PinAnalysis(board.id, truncated=truncated)
    uses = _Finder(text, scan).uses
    return PinAnalysis(
        board.id,
        uses,
        check_uses(uses, board, scan.wifi),
        scan.wifi,
        True,
        truncated=truncated,
    )


def _parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except SyntaxError, ValueError, RecursionError, MemoryError:
        return None


class _Scan:
    """One bounded walk in source order: calls, whether ``machine`` / a radio is imported."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.calls: list[ast.Call] = []
        self.micropython = False
        self.wifi = False
        self.truncated = False
        stack: list[ast.AST] = [tree]
        count = 0
        while stack:
            node = stack.pop()
            count += 1
            if count > MAX_NODES:
                self.truncated = True
                break
            if isinstance(node, ast.Call):
                self.calls.append(node)
            elif isinstance(node, ast.Import):
                self._modules(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                self._modules([node.module or ""] if not node.level else [])
            stack.extend(reversed(list(ast.iter_child_nodes(node))))  # source order

    def _modules(self, names: Iterable[str]) -> None:
        for name in names:
            top = name.split(".")[0]
            if top == "machine":
                self.micropython = True
            elif top in RADIO_MODULES:
                self.wifi = True


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _attr(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


class _Finder:
    def __init__(self, text: str, scan: _Scan) -> None:
        self.lines = split_lines(text)
        self._cols: dict[int, LineColumns] = {}
        self.consts = self._constants(scan.tree)
        self._uses: list[PinUse] = []
        self.inner: set[int] = set()  # Pin(...) calls already counted by their wrapper
        calls = sorted(scan.calls, key=lambda c: (c.lineno, c.col_offset))
        for call in calls:  # wrappers first, so their inner Pin(...) is not a plain use
            if _name(call.func) in WRAPPERS or _name(call.func) in BUSES:
                self._wrapper(call)
        for call in calls:
            if _name(call.func) == "Pin" and id(call) not in self.inner:
                self._pin(call, "pin", None)
        self._uses.sort(key=lambda u: (u.range.start, u.range.end))
        self.uses = tuple(self._uses)

    @staticmethod
    def _constants(tree: ast.Module) -> dict[str, int | str]:
        out: dict[str, int | str] = {}
        bad: set[str] = set()  # assigned twice with different values, or not a literal
        for node in tree.body:
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                bad.add(node.target.id)
                continue
            literal = (
                value.value
                if isinstance(value, ast.Constant)
                and isinstance(value.value, int | str)
                and not isinstance(value.value, bool)
                else None
            )
            for t in targets:
                if not isinstance(t, ast.Name):
                    continue
                if literal is None or (t.id in out and out[t.id] != literal):
                    bad.add(t.id)
                else:
                    out[t.id] = literal
        return {k: v for k, v in out.items() if k not in bad}

    def _pos(self, line: int, col: int) -> tuple[Pos, Pos]:
        """(byte position, character position) of an ast ``(lineno, col_offset)``."""
        i = line - 1
        cols = self._cols.get(i)
        if cols is None:
            cols = self._cols[i] = LineColumns(self.lines[i] if i < len(self.lines) else "")
        return Pos(i, col), Pos(i, cols.convert(col, "utf-8", "utf-32"))

    def _span(self, node: ast.expr) -> tuple[Span, Span]:
        a, ca = self._pos(node.lineno, node.col_offset)
        b, cb = self._pos(node.end_lineno or node.lineno, node.end_col_offset or node.col_offset)
        return Span(a, b), Span(ca, cb)

    def _value(self, node: ast.expr | None) -> int | str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, int | str):
            return None if isinstance(node.value, bool) else node.value
        if isinstance(node, ast.Name):
            return self.consts.get(node.id)
        return None

    def _add(
        self, node: ast.expr, pin: int | str, role: str, output: bool | None, pull: bool
    ) -> None:
        span, chars = self._span(node)
        self._uses.append(PinUse(pin, role, output, pull, span, chars))

    def _pin(self, call: ast.Call, role: str, output: bool | None) -> None:
        """A ``Pin(id, mode, pull)`` call."""
        ident = call.args[0] if call.args else _kw(call, "id")
        pin = self._value(ident)
        if pin is None or ident is None:
            return
        mode = _attr(call.args[1] if len(call.args) > 1 else _kw(call, "mode"))
        pull = _attr(call.args[2] if len(call.args) > 2 else _kw(call, "pull"))
        if output is None and mode is not None:
            output = mode in OUT_MODES if mode in OUT_MODES | {"IN"} else None
        self._add(ident, pin, role, output, pull in PULLS)

    def _pin_arg(self, node: ast.expr | None, role: str, output: bool | None) -> None:
        """A wrapper's pin argument: a ``Pin(...)`` call or a plain number / name."""
        if node is None:
            return
        if isinstance(node, ast.Call) and _name(node.func) == "Pin":
            self.inner.add(id(node))
            self._pin(node, role, output)
            return
        pin = self._value(node)
        if pin is not None:
            self._add(node, pin, role, output, False)

    def _wrapper(self, call: ast.Call) -> None:
        name = _name(call.func) or ""
        if name in BUSES:
            bus = BUSES[name]
            for kw in call.keywords:
                if kw.arg in BUS_PINS:
                    self._pin_arg(kw.value, f"{bus}.{kw.arg}", BUS_PINS[kw.arg])
            return
        role, output = WRAPPERS[name]
        arg = call.args[0] if call.args else _kw(call, "pin") or _kw(call, "id")
        if name == "ADC" and isinstance(arg, ast.Constant | ast.Name):
            value = self._value(arg)
            if isinstance(value, int):  # rp2: ADC(0..3) is a channel, ADC(26..29) a GPIO
                self._add(arg, value, "adc.id", False, False)
                return
        if name == "Signal" and isinstance(arg, ast.Call) and _name(arg.func) == "Pin":
            return  # the Pin(...) inside is a plain use
        self._pin_arg(arg, role, output)


def resolve(use: PinUse, board: Board) -> int | None:
    """The GPIO a use names on ``board`` (None: a name that is not a GPIO, or a channel the
    board does not have)."""
    if isinstance(use.pin, str):
        return board.named.get(use.pin)
    if use.role == "adc.id" and board.adc_channels:
        if use.pin in board.adc_channels:
            return board.adc_channels[use.pin]
        return use.pin if use.pin >= 26 else None
    return use.pin


def check_uses(
    uses: tuple[PinUse, ...], board: Board, wifi: bool = False
) -> tuple[PinDiagnostic, ...]:
    """What is wrong with each use on ``board``, sorted by position."""
    out: list[PinDiagnostic] = []
    peripherals: dict[int, list[PinUse]] = {}
    for use in uses:
        if use.role == "adc.id" and isinstance(use.pin, int) and use.pin in board.adc_internal:
            continue
        gpio = resolve(use, board)
        if gpio is None:
            if isinstance(use.pin, str):
                if use.pin not in board.named:
                    out.append(_d(use, "warning", "unknown-name",
                                  f'{board.name} has no pin named "{use.pin}"'))  # fmt: skip
                # a known name that is not a GPIO (Pin("LED") on the Pico W): fine
            elif use.role == "adc.id":
                out.append(_d(use, "error", "no-adc", f"{board.name} has no ADC channel {use.pin}"))
            continue
        info = board.pin(gpio)
        if info is None:
            out.append(_d(use, "error", "no-gpio", f"GPIO {gpio} does not exist on {board.name}"))
            continue
        out.extend(_problems(use, gpio, info, board, wifi))
        if use.role != "pin":  # a peripheral: two different ones on a pin clash
            peripherals.setdefault(gpio, []).append(use)
    for gpio, group in peripherals.items():
        if len({u.role for u in group}) < 2:
            continue
        first = group[0]
        for u in group[1:]:
            if u.role != first.role:
                msg = f"GPIO {gpio} is also {first.role} on line {first.line + 1}"
                out.append(_d(u, "warning", "duplicate", msg))
    out.sort(key=lambda d: (d.range.start, d.range.end))
    return tuple(out)


_ERR = DiagSeverity.ERROR
_WARN = DiagSeverity.WARNING


def _d(use: PinUse, severity: str, code: str, message: str) -> PinDiagnostic:
    sev = _ERR if severity == "error" else _WARN
    return PinDiagnostic(use.range, use.char_range, sev, message, use.pin, code)


def _problems(
    use: PinUse, gpio: int, info: PinInfo, board: Board, wifi: bool
) -> list[PinDiagnostic]:
    out: list[PinDiagnostic] = []
    role = use.role.split(".")[0]
    label = f"GPIO {gpio}"
    for note in info.notes:
        if note.severity == "info" or (note.tag == "adc2" and role != "adc"):
            continue
        out.append(_d(use, note.severity, note.tag, f"{label}: {note.text}"))
    if role == "adc":
        if info.adc is None:
            msg = f"{label} has no ADC on {board.name}{_hint(board, 'adc')}"
            out.append(_d(use, "error", "no-adc", msg))
        elif info.adc2 and wifi and board.adc2_needs_wifi_off:
            msg = f"{label} is {info.adc}: ADC2 cannot read while WiFi is on"
            out.append(_d(use, "warning", "adc2-wifi", msg))
    if role == "touch" and info.touch is None:
        msg = f"{label} is no touch pin{_hint(board, 'touch')}"
        out.append(_d(use, "error", "no-touch", msg))
    if role == "dac" and info.dac is None:
        out.append(_d(use, "error", "no-dac", f"{label} has no DAC{_hint(board, 'dac')}"))
    if use.output and info.input_only:
        what = "Pin.OUT" if use.role == "pin" else use.role
        msg = f"{label} is input only: {what} cannot drive it"
        out.append(_d(use, "error", "input-only", msg))
    if use.pull and info.no_pull:
        msg = f"{label} has no internal pull: add a resistor"
        out.append(_d(use, "warning", "no-pull", msg))
    return out


def _hint(board: Board, cap: str) -> str:
    pins = [p.gpio for p in board.pins.values() if getattr(p, cap) and p.worst() != "error"]
    if not pins:
        return f" (the {board.chip} has none)"
    return f" (these do: {_ranges(pins)})"


def _ranges(nums: list[int]) -> str:
    nums = sorted(nums)
    parts: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(parts)
