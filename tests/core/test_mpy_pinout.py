"""The Pinout pane's data (core/mpy_pinout.py): rows, badges, uses, diagnostics, counts."""

from __future__ import annotations

import json
from typing import Any

import pytest

from untitled3000.core.mpy_board_resolve import Resolution
from untitled3000.core.mpy_boards import BOARDS
from untitled3000.core.mpy_pinout import (
    HINT_NO_FILE,
    HINT_NOT_MPY,
    HINT_STALE,
    build_pinout,
    parse_command,
)
from untitled3000.core.mpy_pins import analyze_pins

ESP = """\
from machine import Pin, I2C, ADC
i2c = I2C(0, scl=Pin(22), sda=Pin(21))
led = Pin(2, Pin.OUT)
flash = Pin(6, Pin.OUT)
adc = ADC(Pin(36))
"""
PICO = """\
import machine
led = machine.Pin("LED", machine.Pin.OUT)
p = machine.Pin(15)
"""


def _build(board_id: str, text: str | None, source: str = "setting", **kw: Any) -> dict[str, Any]:
    board = BOARDS[board_id]
    analysis = analyze_pins(text, board) if text is not None else None
    return build_pinout(board, analysis, Resolution(board_id, source), **kw)  # type: ignore[arg-type]


def _row(model: dict[str, Any], gpio: int) -> dict[str, Any]:
    return next(r for r in model["rows"] if r["gpio"] == gpio)


@pytest.mark.parametrize("board_id", sorted(BOARDS))
def test_every_board_builds_and_is_json_able(board_id: str) -> None:
    model = _build(board_id, None)
    board = BOARDS[board_id]
    assert [r["gpio"] for r in model["rows"]] == sorted(board.pins)
    assert model["counts"]["total"] == len(board.pins)
    assert model["board"]["id"] == board_id
    json.dumps(model)  # nothing exotic in it
    assert {b["id"] for b in model["boards"]} == set(BOARDS)


def test_capability_and_note_badges() -> None:
    model = _build("esp32", None)
    r36 = _row(model, 36)
    assert {"k": "adc", "t": "ADC1_CH0"} in r36["caps"]
    assert any(c["k"] == "input_only" for c in r36["caps"])
    assert any(c["k"] == "touch" for c in _row(model, 4)["caps"])
    assert any(c["k"] == "dac" for c in _row(model, 25)["caps"])
    r6 = _row(model, 6)
    assert r6["worst"] == "error" and any(n["tag"] == "flash" for n in r6["notes"])
    assert all({"sev", "tag", "text"} <= n.keys() for n in r6["notes"])
    assert "flash" in r6["search"] and "gpio6" in r6["search"]


def test_uses_are_mapped_to_rows_with_one_based_lines() -> None:
    model = _build("esp32", ESP)
    scl = _row(model, 22)["uses"]
    assert scl and scl[0]["role"] == "i2c.scl" and scl[0]["line"] == 2
    assert _row(model, 21)["uses"][0]["role"] == "i2c.sda"
    assert _row(model, 36)["used"] and not _row(model, 5)["used"]
    assert model["counts"]["used"] >= 4
    idx = [u["i"] for r in model["rows"] for u in r["uses"]]
    assert len(idx) == len(set(idx))  # every chip points at its own use


def test_named_pins_map_to_their_gpio() -> None:
    model = _build("rp2040", PICO)
    led = BOARDS["rp2040"].named["LED"]
    assert led is not None
    row = _row(model, led)
    assert "LED" in row["names"]
    assert any(u["pin"] == "LED" for u in row["uses"])
    assert _row(model, 15)["uses"]


def test_a_name_that_is_not_a_gpio_is_unmapped() -> None:
    assert BOARDS["rp2040w"].named["LED"] is None
    model = _build("rp2040w", PICO)
    assert any(u["pin"] == "LED" for u in model["unmapped"])
    assert model["counts"]["unmapped"] >= 1


def test_diagnostics_mark_rows() -> None:
    model = _build("esp32", ESP)
    r6 = _row(model, 6)
    assert r6["mark"] == "error" and r6["diags"][0]["line"] == 4
    assert r6["diags"][0]["sev"] == "error" and r6["diags"][0]["message"]
    assert model["counts"]["errors"] >= 1
    assert _row(model, 22)["mark"] is None


def test_free_and_safe() -> None:
    model = _build("esp32", ESP)
    assert not _row(model, 6)["safe"] and not _row(model, 6)["free"]
    assert _row(model, 22)["safe"] and not _row(model, 22)["free"]  # used
    assert _row(model, 23)["free"]
    assert model["counts"]["free"] == sum(1 for r in model["rows"] if r["free"])


def test_filters_only_for_capabilities_the_board_has() -> None:
    assert _build("esp32", None)["filters"] == ["adc", "touch", "dac", "pwm"]
    rp = _build("rp2040", None)["filters"]
    assert "touch" not in rp and "dac" not in rp and "adc" in rp and "pwm" in rp
    # PWM-safe: output-capable and no error note
    esp = _build("esp32", None)
    assert "pwm" not in _row(esp, 36)["has"] and "pwm" not in _row(esp, 6)["has"]
    assert "pwm" in _row(esp, 23)["has"]


def test_hints() -> None:
    assert _build("esp32", None, file_active=False)["file"]["hint"] == HINT_NO_FILE
    assert _build("esp32", None)["file"]["hint"] == HINT_NOT_MPY
    plain = _build("esp32", "x = 1\n")
    assert plain["file"]["hint"] == HINT_NOT_MPY and not plain["file"]["analysed"]
    ok = _build("esp32", ESP)
    assert ok["file"]["hint"] == "" and ok["file"]["analysed"]
    board = BOARDS["esp32"]
    stale = analyze_pins("def (:\n", board, analyze_pins(ESP, board))
    model = build_pinout(board, stale, Resolution("esp32", "setting"))
    assert model["file"]["hint"] == HINT_STALE and model["file"]["stale"]
    assert _row(model, 22)["used"]


def test_header_carries_source_problem_and_setting() -> None:
    board = BOARDS["esp32s3"]
    res = Resolution("esp32s3", "comment", "unknown board 'x' in the micropython.board setting")
    model = build_pinout(board, None, res, setting="x")
    assert model["source"] == "comment" and "unknown board" in model["problem"]
    assert model["setting"] == "x"
    assert build_pinout(board, None, None)["source"] == "default"


def test_parse_command() -> None:
    assert parse_command({"type": "jump", "use": 3}) == ("jump", 3)
    assert parse_command({"type": "board", "board": "esp32s3"}) == ("board", "esp32s3")
    assert parse_command({"type": "board", "board": ""}) == ("board", "")
    for bad in (
        None,
        "jump",
        {},
        {"type": "jump"},
        {"type": "jump", "use": -1},
        {"type": "jump", "use": True},
        {"type": "jump", "use": "1"},
        {"type": "board", "board": "nope"},
        {"type": "board", "board": 3},
        {"type": "other"},
    ):
        assert parse_command(bad) is None
