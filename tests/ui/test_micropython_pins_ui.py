"""GUI tests of the MicroPython pin checks: squiggles and Problems rows for pin mistakes, the
board of a file (``# board:``), the ``micropython.pin_checks`` setting, hover on a pin.

(Written without a display at hand: run them with ``uv run pytest tests/ui -m gui -k pins``.)"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump
from untitled3000.core.settings import parse_settings_object
from untitled3000.services.lsp.uris import path_to_uri
from untitled3000.ui.lsp.bridge import view_uri

FLASH = "import machine\nfrom machine import Pin\np = Pin(6, Pin.OUT)\n"
INPUT_ONLY = "import machine\nfrom machine import Pin\nled = Pin(34, Pin.OUT)\n"


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def codes(frame: Any, view: Any) -> list[str]:
    store = frame.micropython.pins.store
    return [str(d.code) for d in store.get(view_uri(view))]


def open_view(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


def set_user(frame: Any, **mp: Any) -> None:
    frame.app.settings.set_layer("user", parse_settings_object({"micropython": mp}))


def test_flash_pin_is_a_diagnostic(u3k: Any, tmp_path: Path) -> None:
    path = write(tmp_path / "proj" / "main.py", FLASH)
    view = open_view(u3k, path)
    assert pump(lambda: codes(u3k, view) == ["flash"], timeout=5)
    d = u3k.micropython.pins.store.get(path_to_uri(path))[0]
    assert d.source == "micropython" and d.range.start.line == 2
    assert "GPIO 6" in d.message
    analysis = u3k.micropython.pins.analysis_for(view)
    assert analysis is not None and analysis.micropython and analysis.board_id == "esp32"
    pane = u3k.problems
    pane.ensure_built()
    assert pump(lambda: len(pane.rows) == 1)  # the Problems pane lists it


def test_ordinary_python_file_has_no_diagnostics(u3k: Any, tmp_path: Path) -> None:
    view = open_view(u3k, write(tmp_path / "proj" / "plain.py", "x = 6\nprint(x)\n"))
    assert pump(lambda: u3k.micropython.pins.analysis_for(view) is not None, timeout=5)
    assert codes(u3k, view) == []


def test_board_comment_changes_the_result(u3k: Any, tmp_path: Path) -> None:
    view = open_view(u3k, write(tmp_path / "proj" / "b.py", INPUT_ONLY))
    assert pump(lambda: codes(u3k, view) == ["input-only"], timeout=5)
    view.InsertText(0, "# board: rp2040\n")  # GPIO 34 does not exist on a Pico
    assert pump(lambda: codes(u3k, view) == ["no-gpio"], timeout=5)
    view.SetText("# board: esp32s3\n" + INPUT_ONLY.replace("34", "4"))
    assert pump(lambda: codes(u3k, view) == [], timeout=5)


def test_diagnostics_follow_edits(u3k: Any, tmp_path: Path) -> None:
    view = open_view(u3k, write(tmp_path / "proj" / "e.py", FLASH))
    assert pump(lambda: codes(u3k, view) == ["flash"], timeout=5)
    view.SetText(FLASH.replace("Pin(6", "Pin(18"))
    assert pump(lambda: codes(u3k, view) == [], timeout=5)  # debounced, off the GUI thread


def test_setting_off_clears_and_stops(u3k: Any, tmp_path: Path) -> None:
    view = open_view(u3k, write(tmp_path / "proj" / "s.py", FLASH))
    assert pump(lambda: codes(u3k, view) == ["flash"], timeout=5)
    set_user(u3k, pin_checks=False)
    assert pump(lambda: codes(u3k, view) == [], timeout=5)
    assert u3k.micropython.pins.analysis_for(view) is None
    view.SetText(FLASH + "q = Pin(7, Pin.OUT)\n")
    assert not pump(lambda: codes(u3k, view) != [], timeout=1.5)  # nothing runs
    set_user(u3k, pin_checks=True)
    assert pump(lambda: codes(u3k, view) == ["flash", "flash"], timeout=5)


def test_untitled_tab_is_checked_and_cleaned(u3k: Any) -> None:
    view = u3k.new_file()
    view.SetText(FLASH)
    view.buffer.syntax = "python"
    u3k.micropython.pins.check(view)
    assert pump(lambda: codes(u3k, view) == ["flash"], timeout=5)
    view.SetSavePoint()
    store = u3k.micropython.pins.store
    assert u3k.close_view(view)
    assert pump(lambda: len(store) == 0)


def test_hover_on_a_pin(u3k: Any, tmp_path: Path) -> None:
    text = (
        "import machine\nfrom machine import Pin, ADC\nLED = 34\na = ADC(Pin(LED))\nb = Pin(34)\n"
    )
    view = open_view(u3k, write(tmp_path / "proj" / "h.py", text))
    pins = u3k.micropython.pins
    assert pump(lambda: pins.applies(view), timeout=5)
    offset = view.PositionFromLine(3) + len("a = ADC(Pin(")
    md = pins.hover_markdown(view, offset)
    assert "GPIO 34" in md and "input only" in md and "also used at line 5" in md
    assert pins.hover_markdown(view, view.PositionFromLine(0)) == ""
    assert view.hover_bound  # the mouse dwell is wired without a language server
    view.InsertText(0, "\n")  # the text moved: no stale hover
    assert pins.hover_markdown(view, offset + 1) == ""


def test_analysis_listener_and_stale_text(u3k: Any, tmp_path: Path) -> None:
    pins = u3k.micropython.pins
    seen: list[Any] = []
    sub = pins.on_analysis_changed(lambda view, analysis: seen.append(analysis))
    view = open_view(u3k, write(tmp_path / "proj" / "l.py", FLASH))
    assert pump(lambda: any(a is not None and a.diagnostics for a in seen), timeout=5)
    view.SetText(FLASH + "def broken(:\n")  # does not parse: the squiggle stays
    assert pump(lambda: seen[-1] is not None and seen[-1].stale, timeout=5)
    assert codes(u3k, view) == ["flash"]
    sub.dispose()
