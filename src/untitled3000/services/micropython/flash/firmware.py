"""Reading a firmware file for :func:`~untitled3000.core.mpy_flash.check_firmware`."""

from __future__ import annotations

import asyncio
from pathlib import Path

from untitled3000.core import mpy_flash
from untitled3000.core.mpy_boards import Board
from untitled3000.core.mpy_flash import FirmwareCheck


def validate_firmware_sync(board: Board, path: Path) -> FirmwareCheck:
    """Blocking: stat and read what the check needs (the whole file for a ``.uf2``, its first
    bytes for a ``.bin``; nothing for a file that is already too big or missing)."""
    try:
        size = path.stat().st_size
    except OSError as e:
        return FirmwareCheck((f"Cannot read the firmware file: {e.strerror or e}.",))
    if not path.is_file():
        return FirmwareCheck(("The firmware path is not a file.",))
    data = b""
    if 0 < size <= mpy_flash.MAX_FIRMWARE_BYTES:
        want = size if mpy_flash.expected_extension(board) == ".uf2" else 16
        try:
            with path.open("rb") as f:
                data = f.read(want)
        except OSError as e:
            return FirmwareCheck((f"Cannot read the firmware file: {e.strerror or e}.",))
    return mpy_flash.check_firmware(board, path.name, size, data)


async def validate_firmware(board: Board, path: Path) -> FirmwareCheck:
    """:func:`validate_firmware_sync` in a worker thread (a UF2 is read whole, ~1-2 MB)."""
    return await asyncio.to_thread(validate_firmware_sync, board, path)
