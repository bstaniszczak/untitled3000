"""GUI tests of the Pinout pane (ui/micropython/pinout.py): the toggle command, the model the
page receives for an ESP32 file, a click on a use jumps to its line, the board picker writes
the setting, a hidden pane does no work. The page's JavaScript is not driven here (its pure
filter is tested under node in tests/core/test_pinout_js.py); the messages the page posts are
fed to the pane's own handler. The model itself: tests/core/test_mpy_pinout.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump

ESP = """\
# board: esp32
from machine import Pin, I2C
i2c = I2C(0, scl=Pin(22), sda=Pin(21))
flash = Pin(6, Pin.OUT)
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def _row(model: dict[str, Any], gpio: int) -> dict[str, Any]:
    return next(r for r in model["rows"] if r["gpio"] == gpio)


def _pane(frame: Any) -> Any:
    return frame.panes.pane("pinout").window


def _show(frame: Any) -> Any:
    assert frame.run_command("micropython.toggle_pinout")
    assert frame.panes.is_shown("pinout")
    return _pane(frame)


def test_command_toggles_the_pane(u3k: Any) -> None:
    assert not u3k.panes.is_shown("pinout")
    pane = _show(u3k)
    assert pump(lambda: pane.active)
    assert u3k.run_command("micropython.toggle_pinout")
    assert not u3k.panes.is_shown("pinout")
    assert pump(lambda: not pane.active)


def test_the_page_gets_the_model_of_an_esp32_file(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None and _row(pane.last_model, 22)["used"], 10)
    model = pane.last_model
    assert model["board"]["id"] == "esp32" and model["source"] == "comment"
    assert _row(model, 22)["uses"][0]["role"] == "i2c.scl"
    assert _row(model, 6)["mark"] == "error"
    assert pane.page.built and pane.sent >= 1


def test_a_non_python_tab_shows_the_board_without_uses(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, write(tmp_path / "notes.txt", "hello\n"))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None)
    model = pane.last_model
    assert model["counts"]["used"] == 0 and model["file"]["hint"]
    assert model["source"] == "default"


def test_editing_the_file_updates_the_model(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None and _row(pane.last_model, 22)["used"], 10)
    view.AppendText("led = Pin(2, Pin.OUT)\n")
    assert pump(lambda: _row(pane.last_model, 2)["used"], 10)


def test_a_click_on_a_use_jumps_to_its_line(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None and _row(pane.last_model, 22)["used"], 10)
    use = _row(pane.last_model, 22)["uses"][0]
    pane._on_command({"type": "jump", "use": use["i"]})
    assert view.LineFromPosition(view.GetCurrentPos()) == use["line"] - 1
    assert view.GetSelectedText() == "22"  # the pin expression is selected


def test_a_bad_page_message_is_ignored(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None)
    pos = view.GetCurrentPos()
    pane._on_command({"type": "jump", "use": 999})
    pane._on_command({"type": "board", "board": "no-such-board"})
    pane._on_command("jump")
    assert view.GetCurrentPos() == pos
    assert u3k.app.settings.get("micropython.board", "") == ""


def test_the_board_picker_writes_the_setting(u3k: Any, tmp_path: Path) -> None:
    _open(u3k, write(tmp_path / "plain.txt", "x\n"))
    pane = _show(u3k)
    assert pump(lambda: pane.last_model is not None)
    pane._on_command({"type": "board", "board": "esp32s3"})
    assert pump(lambda: u3k.app.settings.get("micropython.board") == "esp32s3", timeout=5)
    assert pump(lambda: pane.last_model["board"]["id"] == "esp32s3", timeout=5)
    assert pane.last_model["setting"] == "esp32s3" and pane.last_model["source"] == "setting"


def test_a_hidden_pane_does_no_work(u3k: Any, tmp_path: Path) -> None:
    pane = _pane(u3k)
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    view.AppendText("x = 1\n")
    pump(lambda: False, timeout=1.0)
    assert not pane.active and not pane.page.built  # the web view is created on first show
    assert pane.local.runs == 0 and pane.sent == 0 and pane.last_model is None
    _show(u3k)
    assert pump(lambda: pane.last_model is not None, timeout=5)
    assert u3k.run_command("micropython.toggle_pinout")  # hide again
    assert pump(lambda: not pane.active)
    model = pane.last_model
    view.AppendText("y = 2\n")
    pump(lambda: False, timeout=1.5)
    # hidden: no new model is built (pane.sent is no guide: the page's late "ready" replays
    # the last model by itself); the shared checks keep running
    assert pane.last_model is model
    assert pane.local.runs == 0  # the file was analysed by the shared controller only


def test_the_pane_uses_the_shared_analysis(u3k: Any, tmp_path: Path) -> None:
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    pins = u3k.micropython.pins
    assert pane.source is pins
    assert pump(lambda: pins.analysis_for(view) is not None, timeout=5)
    assert pump(lambda: pane._analysis is pins.analysis_for(view), timeout=5)
    assert pane.local.runs == 0  # not analysed a second time


def test_the_pane_falls_back_to_its_own_analysis_when_pin_checks_are_off(
    u3k: Any, tmp_path: Path
) -> None:
    from untitled3000.core.settings import parse_settings_object

    off = parse_settings_object({"micropython": {"pin_checks": False}})
    u3k.app.settings.set_layer("user", off)
    view = _open(u3k, write(tmp_path / "esp.py", ESP))
    pane = _show(u3k)
    assert pane.source is pane.local
    assert pump(lambda: pane.local.runs >= 1 and pane._analysis is not None, timeout=5)
    assert u3k.micropython.pins.analysis_for(view) is None
