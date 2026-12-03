"""MicroPython firmware flashing (wx-free): the service behind "Flash Firmware…".

* ESP32 family — :func:`flash_esp` runs esptool from a managed environment
  (:class:`EsptoolEnv`, esptool pinned to :data:`ESPTOOL_VERSION`);
* RP2040 — :func:`list_uf2_drives` finds the BOOTSEL drive, :func:`flash_uf2` copies the
  ``.uf2`` file to it.

Both return a :class:`FlashResult`, report :class:`FlashProgress` to a callback on the loop
thread, are cancellable with a :class:`FlashCancel` and take the ``before`` / ``after``
hooks that close / reopen the device session (the port must be free while flashing).
:func:`validate_firmware` checks a file before the dialog even starts. See
``docs/dev/micropython.md`` ("Firmware flashing").
"""

from __future__ import annotations

from untitled3000.services.micropython.flash.env import (
    ESPTOOL_VERSION,
    EsptoolEnv,
    FlashEnvError,
)
from untitled3000.services.micropython.flash.esp import flash_esp
from untitled3000.services.micropython.flash.firmware import (
    validate_firmware,
    validate_firmware_sync,
)
from untitled3000.services.micropython.flash.models import (
    FlashCancel,
    FlashProgress,
    FlashResult,
    ProgressCallback,
    SessionHook,
)
from untitled3000.services.micropython.flash.uf2 import (
    flash_uf2,
    list_uf2_drives,
    list_uf2_drives_sync,
)

__all__ = [
    "ESPTOOL_VERSION",
    "EsptoolEnv",
    "FlashCancel",
    "FlashEnvError",
    "FlashProgress",
    "FlashResult",
    "ProgressCallback",
    "SessionHook",
    "flash_esp",
    "flash_uf2",
    "list_uf2_drives",
    "list_uf2_drives_sync",
    "validate_firmware",
    "validate_firmware_sync",
]
