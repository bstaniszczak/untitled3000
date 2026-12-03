"""Pin hover text and the analysis scheduling rules (pure)."""

from __future__ import annotations

from untitled3000.core.mpy_boards import Board, find_board
from untitled3000.core.mpy_pin_hover import capabilities, pin_hover, use_at
from untitled3000.core.mpy_pin_sched import RunKey, Settle, is_current, needs_run
from untitled3000.core.mpy_pins import PinAnalysis, analyze_pins
from untitled3000.core.textpos import Pos

HEAD = "import machine\nfrom machine import Pin, ADC\n"


def board(name: str) -> Board:
    b = find_board(name)
    assert b is not None
    return b


def hover(body: str, line: int, col: int, name: str = "esp32") -> str:
    a = analyze_pins(HEAD + body, board(name))
    return pin_hover(a, board(name), Pos(line, col))


def test_hover_basics() -> None:
    text = hover("p = Pin(34, Pin.IN)\n", 2, 10)
    assert "GPIO 34" in text
    assert "input only" in text
    assert "ADC1_CH6" in text
    assert "ESP32" in text


def test_hover_notes_with_severity() -> None:
    text = hover("p = Pin(6, Pin.OUT)\n", 2, 8)
    assert "**error** (flash)" in text


def test_hover_other_uses() -> None:
    text = hover("a = Pin(4)\nb = ADC(Pin(4))\n", 2, 8)
    assert "also used at line 4 (adc)" in text
    # and from the other side
    other = hover("a = Pin(4)\nb = ADC(Pin(4))\n", 3, 12)
    assert "also used at line 3 (pin)" in other


def test_hover_named_constant_and_board_name() -> None:
    text = hover("LED = 2\np = Pin(LED, Pin.OUT)\n", 3, 10)
    assert "GPIO 2" in text
    pico = hover('p = Pin("LED", Pin.OUT)\n', 2, 10, "rp2040w")
    assert "not a GPIO" in pico
    unknown = hover('p = Pin("NOPE")\n', 2, 10)
    assert "no pin with this name" in unknown


def test_hover_outside_pin_is_empty() -> None:
    assert hover("p = Pin(4)\n", 2, 0) == ""
    assert hover("p = Pin(4)\n", 0, 0) == ""


def test_hover_rp2_adc_channel() -> None:
    text = hover("a = ADC(0)\n", 2, 8, "rp2040")
    assert "GPIO 26" in text
    internal = hover("a = ADC(4)\n", 2, 8, "rp2040")
    assert "internal" in internal


def test_hover_nonexistent_gpio() -> None:
    assert "does not exist" in hover("p = Pin(77)\n", 2, 10)


def test_use_at_picks_the_innermost() -> None:
    a = analyze_pins(HEAD + "a = ADC(Pin(5))\n", board("esp32"))
    u = use_at(a, Pos(2, 13))
    assert u is not None and u.pin == 5
    assert use_at(PinAnalysis("esp32"), Pos(0, 0)) is None


def test_capabilities_plain_pin() -> None:
    info = board("esp32").pin(18)
    assert info is not None
    assert capabilities(info) == []


def test_run_key_rules() -> None:
    k = RunKey(1, 10, "esp32")
    assert needs_run(None, k)
    assert not needs_run(k, k)
    assert needs_run(k, RunKey(1, 11, "esp32"))
    assert needs_run(k, RunKey(1, 10, "rp2040"))
    assert needs_run(k, RunKey(1, 10, "esp32", 1))
    assert is_current(k, RunKey(1, 10, "esp32"))
    assert not is_current(k, RunKey(1, 11, "esp32"))


def test_settle_waits_for_quiet() -> None:
    s = Settle(2)
    assert not s.feed(5)
    assert not s.feed(6)  # moved
    assert s.feed(6)  # quiet
    assert s.feed(6)
    assert not s.feed(7)
    s.reset()
    assert not s.feed(7)
