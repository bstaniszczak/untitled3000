"""A fake ``esptool`` for the flashing tests: ``[sys.executable, fake_esptool.py, <args>]``.

It understands the esptool 5 command line the editor builds (global options, then
``erase-flash`` or ``write-flash <offset> <file>``), prints output the way esptool does
(``Connecting...``, a ``\\r``-redrawn "Writing at 0x... (NN %)" line, ``Hash of data verified.``,
``Hard resetting...``) and never touches a serial port.

Switches (environment variables): ``FAKE_ESPTOOL_MODE`` = ``ok`` (default), ``connect``
(Failed to connect, exit 2), ``busy`` (port could not be opened), ``wrong_chip``, ``slow``
(prints "Writing" at 5 % and then sleeps 60 s: cancellation tests), ``slow_connect`` (sleeps
while connecting); ``FAKE_ESPTOOL_LOG`` = a file that gets one JSON line per call (its argv).
"""

from __future__ import annotations

import json
import os
import sys
import time


def out(text: str, *, err: bool = False) -> None:
    (sys.stderr if err else sys.stdout).write(text)
    (sys.stderr if err else sys.stdout).flush()


def main(args: list[str]) -> int:
    log = os.environ.get("FAKE_ESPTOOL_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(args) + "\n")
    mode = os.environ.get("FAKE_ESPTOOL_MODE", "ok")
    command = next((a for a in args if a in ("erase-flash", "write-flash")), "")
    port = args[args.index("--port") + 1] if "--port" in args else "?"
    out("esptool v5.7.0\n")
    out(f"Serial port {port}\n")
    if mode == "busy":
        out(
            f"Could not open {port}, the port is busy or doesn't exist.\n"
            "(PermissionError(13, 'Access is denied.', None, 5))\n",
            err=True,
        )
        return 2
    out("Connecting...")
    if mode == "slow_connect":
        time.sleep(60)
    if mode == "connect":
        for _ in range(3):
            out(".")
        out(
            "\n\nA fatal error occurred: Failed to connect to ESP32: No serial data received.\n",
            err=True,
        )
        return 2
    out("....\nChip is ESP32-D0WDQ6\n")
    if mode == "wrong_chip":
        out(
            "\nA fatal error occurred: This chip is ESP32-S3, not ESP32. Wrong chip argument?\n",
            err=True,
        )
        return 2
    if command == "erase-flash":
        out("Erasing flash memory (this may take a while)...\n")
        out("Chip erase completed successfully in 3.2s\nHard resetting via RTS pin...\n")
        return 0
    out("Compressed 1000 bytes to 600...\n")
    for pct in (5, 40, 100):
        out(f"Writing at 0x{0x1000 + pct * 16:08x}... ({pct} %)\r")
        if mode == "slow" and pct == 5:
            time.sleep(60)
    out("\nWrote 1000 bytes (600 compressed) at 0x00001000 in 0.1 seconds\n")
    out("Hash of data verified.\n\nLeaving...\nHard resetting via RTS pin...\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
