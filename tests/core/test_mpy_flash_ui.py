"""core/mpy_flash_ui: what the Flash Firmware dialog allows, texts, the one-flash lock."""

from __future__ import annotations

from untitled3000.core import mpy_flash_ui as ui
from untitled3000.core.mpy_flash_ui import FlashForm, can_flash

ESP_OK = FlashForm(board="esp32s3", firmware="fw.bin", firmware_errors=(), port="COM5")
PICO_OK = FlashForm(board="rp2040", firmware="fw.uf2", firmware_errors=(), drive="E:\\")


def test_complete_forms_can_flash() -> None:
    assert can_flash(ESP_OK) == []
    assert can_flash(PICO_OK) == []


def test_board_is_required() -> None:
    assert can_flash(FlashForm()) == ["Choose the board you are flashing."]
    assert can_flash(FlashForm(board="nonsense", firmware="x")) != []


def test_firmware_states() -> None:
    assert "Choose a firmware file." in can_flash(FlashForm(board="esp32", port="COM5"))
    pending = FlashForm(board="esp32", port="COM5", firmware="a.bin")
    assert can_flash(pending) == ["Checking the firmware file…"]
    bad = FlashForm(board="esp32", port="COM5", firmware="a.uf2", firmware_errors=("wrong ext",))
    assert can_flash(bad) == ["wrong ext"]


def test_esptool_boards_need_a_port_and_uf2_boards_a_drive() -> None:
    assert can_flash(FlashForm(board="esp32", firmware="a", firmware_errors=())) == [
        "Choose the serial port of the board."
    ]
    (reason,) = can_flash(FlashForm(board="rp2040", firmware="a", firmware_errors=()))
    assert "BOOTSEL" in reason
    # a drive does not matter for an ESP, a port not for a Pico
    assert (
        can_flash(FlashForm(board="rp2040", firmware="a", firmware_errors=(), drive="E:\\")) == []
    )
    assert (
        can_flash(
            FlashForm(board="rp2040", firmware="a", firmware_errors=(), drive="E:\\", port="")
        )
        == []
    )


def test_busy_blocks_everything() -> None:
    from dataclasses import replace

    assert can_flash(replace(ESP_OK, busy=True)) == [ui.BUSY_TEXT]


def test_preselect_board_ignores_the_default_fallback() -> None:
    assert ui.preselect_board("default", "esp32") == ""
    assert ui.preselect_board("device", "esp32s3") == "esp32s3"
    assert ui.preselect_board("comment", "rp2040") == "rp2040"
    assert ui.preselect_board("setting", "unknown-board") == ""


def test_progress_text() -> None:
    assert ui.progress_text("ESP32-S3", "writing", 43.2) == "Flashing ESP32-S3: writing 43 %"
    assert ui.progress_text("ESP32", "connecting", None) == "Flashing ESP32: connecting"
    assert ui.progress_text("ESP32", "erasing", None) == "Flashing ESP32: erasing"
    assert ui.progress_text("ESP32", "verifying", 100.0) == "Flashing ESP32: verifying"
    assert "first time only" in ui.progress_text("ESP32", "preparing", None)


def test_confirm_text() -> None:
    plain = ui.confirm_text("ESP32-S3", "COM5", erase=False)
    assert "replaces the firmware on ESP32-S3 at COM5." in plain
    assert "erases" not in plain
    assert "erases all files on the board" in ui.confirm_text("ESP32", "COM5", erase=True)
    assert "drive E:\\" in ui.confirm_text("Pico", "E:\\", erase=False, uf2=True)


def test_troubleshooting_hint_for_connect_and_port_failures() -> None:
    from untitled3000.core.mpy_flash import classify_failure

    connect = classify_failure("Failed to connect to ESP32: No serial data received.", 2).message
    busy = classify_failure("Could not open COM5, the port is busy", 2).message
    link = classify_failure("Lost connection, retrying", 2).message
    chip = classify_failure("This chip is ESP32-S3, not ESP32", 2).message
    assert ui.troubleshooting_hint(connect) == ui.TROUBLESHOOTING
    assert ui.troubleshooting_hint(busy) == ui.TROUBLESHOOTING
    assert ui.troubleshooting_hint(link) == ui.TROUBLESHOOTING
    assert ui.troubleshooting_hint(chip) == ""
    assert ui.troubleshooting_hint("Cancelled") == ""


def test_lock_allows_one_owner() -> None:
    lock = ui.FlashLock()
    assert not lock.active
    assert lock.acquire("a")
    assert lock.held_by("a") and not lock.held_by("b")
    assert not lock.acquire("b")
    lock.release("b")  # not the owner: ignored
    assert lock.active
    lock.release("a")
    assert lock.acquire("b")
