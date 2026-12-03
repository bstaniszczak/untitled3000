"""Serial port discovery and opening links to boards.

Port names (``micropython.port``):

* ``"auto"`` — the most likely board among the connected USB serial ports
  (:func:`resolve_port`),
* ``"COM5"``, ``"/dev/ttyACM0"`` — a serial port (pyserial),
* ``"socket://host:port"`` — a TCP connection (e.g. the fake board server, a network
  serial bridge); ``rfc2217://`` and other pyserial URLs also work,
* ``"fake:<name>"`` — an in-process board (:class:`FakeBoardLike`) registered with
  :func:`register_fake` (tests, UI tests).

Everything here blocks briefly (port enumeration ~10-50 ms on Windows, opening a port up
to a few hundred ms): call it from a worker thread (``asyncio.to_thread``), never from the
GUI thread. :func:`list_ports_async` does that.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import select
import socket
import sys
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from untitled3000.services.micropython.errors import PortError
from untitled3000.services.micropython.models import PortInfo

if TYPE_CHECKING:
    from untitled3000.services.micropython.rawrepl import Link

VID_SILICON_LABS = 0x10C4

# (vid, pid or None = any) → (board family, score). Score ≥ 50 = "likely MicroPython".
_USB_IDS: dict[tuple[int, int | None], tuple[str, int]] = {
    (0xF055, None): ("MicroPython board", 100),  # MicroPython's own VID (pyboard, many ports)
    (0x2E8A, 0x0005): ("Raspberry Pi Pico (MicroPython)", 95),
    (0x2E8A, 0x0003): ("Raspberry Pi RP2 bootloader (no MicroPython yet)", 10),
    (0x2E8A, None): ("Raspberry Pi RP2", 80),
    (0x303A, None): ("Espressif native USB (ESP32-S2/S3/C3/C6)", 80),
    (0x10C4, 0xEA60): ("CP210x USB-UART (ESP32 / ESP8266 board)", 60),
    (0x10C4, None): ("Silicon Labs USB-UART", 55),
    (0x1A86, 0x7523): ("CH340 USB-UART (ESP32 / ESP8266 board)", 60),
    (0x1A86, 0x55D4): ("CH9102 USB-UART (ESP32 board)", 60),
    (0x1A86, None): ("WCH USB-UART", 55),
    (0x239A, None): ("Adafruit board", 70),
    (0x2886, None): ("Seeed Studio board", 65),
    (0x1B4F, None): ("SparkFun board", 65),
    (0x2341, None): ("Arduino board", 55),
    (0x2A03, None): ("Arduino board", 55),
    (0x0D28, 0x0204): ("BBC micro:bit / DAPLink", 60),
    (0x0403, None): ("FTDI USB-UART", 50),
    (0x0483, 0x5740): ("STM32 virtual COM port", 50),
    (0x16C0, 0x0483): ("Teensy", 50),
    (0x1209, None): ("pid.codes board", 50),
}


class FakeBoardLike(Protocol):
    """What ``fake:<name>`` ports need from a registered in-process board (tests, UI tests)."""

    machine: str
    platform: str

    def open(self, name: str | None = None) -> Link:
        """The host end of the board's "USB cable"; raises ``serial.SerialException`` when
        the board is unplugged."""
        ...


_fakes: dict[str, FakeBoardLike] = {}
_fakes_lock = threading.Lock()


def guess_board(vid: int | None, pid: int | None) -> tuple[str | None, int]:
    """Board family and likelihood score (0-100) for USB IDs."""
    if vid is None:
        return None, 0
    hit = _USB_IDS.get((vid, pid)) or _USB_IDS.get((vid, None))
    if hit is None:
        return None, 20 if pid is not None else 0
    return hit


def register_fake(name: str, board: FakeBoardLike) -> Callable[[], None]:
    """Make ``board`` reachable as port ``"fake:<name>"``; returns an unregister function."""
    with _fakes_lock:
        _fakes[name] = board

    def unregister() -> None:
        with _fakes_lock:
            if _fakes.get(name) is board:
                del _fakes[name]

    return unregister


def _fake_ports() -> list[PortInfo]:
    with _fakes_lock:
        items = list(_fakes.items())
    return [
        PortInfo(
            device=f"fake:{name}",
            description=f"Fake MicroPython board ({b.machine})",
            board=f"Fake board ({b.platform})",
            manufacturer="Untitled 3000",
            product="Fake MicroPython",
            score=90,
        )
        for name, b in sorted(items)
    ]


def list_ports(*, include_fakes: bool = True) -> list[PortInfo]:
    """Serial ports, most likely MicroPython boards first (blocking)."""
    from serial.tools import list_ports as lp

    out: list[PortInfo] = []
    try:
        found = lp.comports()
    except Exception:  # pragma: no cover - platform enumeration failure
        found = []
    for p in found:
        vid = p.vid if isinstance(p.vid, int) else None
        pid = p.pid if isinstance(p.pid, int) else None
        board, score = guess_board(vid, pid)
        out.append(
            PortInfo(
                device=str(p.device),
                description=str(p.description or ""),
                vid=vid,
                pid=pid,
                serial_number=p.serial_number,
                manufacturer=p.manufacturer,
                product=p.product,
                hwid=str(p.hwid or ""),
                board=board,
                score=score,
            )
        )
    out.sort(key=lambda p: (-p.score, _natural(p.device)))
    if include_fakes:
        out = _fake_ports() + out
    return out


async def list_ports_async(*, include_fakes: bool = True) -> list[PortInfo]:
    return await asyncio.to_thread(list_ports, include_fakes=include_fakes)


def _natural(name: str) -> tuple[str, int]:
    head = name.rstrip("0123456789")
    tail = name[len(head) :]
    return (head, int(tail) if tail else -1)


def resolve_port(setting: str, ports: list[PortInfo] | None = None) -> str | None:
    """The port to open for a ``micropython.port`` value (``"auto"`` → the first likely
    board, else the first USB serial port; None if there is none)."""
    s = (setting or "auto").strip()
    if s.lower() != "auto":
        return s
    if ports is None:
        ports = list_ports(include_fakes=False)
    for p in ports:
        if p.likely_micropython and not p.device.startswith("fake:"):
            return p.device
    for p in ports:
        if p.vid is not None and not p.device.startswith("fake:"):
            return p.device
    return None


# ---------------------------------------------------------------------------- links


class SerialLink:
    """pyserial port as a :class:`~.rawrepl.Link` (chunked reads via ``in_waiting``)."""

    def __init__(self, ser: Any) -> None:
        self._ser = ser
        self._timeout: float | None = -1.0

    def read_some(self, timeout: float) -> bytes:
        ser = self._ser
        n = ser.in_waiting
        if n:
            return ser.read(n)
        if timeout <= 0:
            return b""
        if self._timeout != timeout:
            ser.timeout = timeout
            self._timeout = timeout
        data = ser.read(1)
        if data:
            n = ser.in_waiting
            if n:
                data += ser.read(n)
        return data

    def write(self, data: bytes) -> None:
        self._ser.write(data)

    def close(self) -> None:
        # ESP32 on Windows: clear RTS before DTR so closing does not reset the board
        # (same as mpremote).
        with contextlib.suppress(Exception):
            self._ser.rts = False
            self._ser.dtr = False
        with contextlib.suppress(Exception):
            self._ser.close()


class SocketLink:
    """A TCP connection (``socket://host:port``) as a :class:`~.rawrepl.Link`."""

    def __init__(self, host: str, port: int, *, connect_timeout: float = 5.0) -> None:
        try:
            self._sock = socket.create_connection((host, port), timeout=connect_timeout)
        except OSError as e:
            raise PortError(f"socket://{host}:{port}", str(e)) from e
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock.setblocking(False)
        self._closed = False

    def read_some(self, timeout: float) -> bytes:
        if self._closed:
            raise ConnectionResetError("socket closed")
        r, _, _ = select.select([self._sock], [], [], max(0.0, timeout))
        if not r:
            return b""
        try:
            data = self._sock.recv(65536)
        except BlockingIOError:
            return b""
        if not data:
            raise ConnectionResetError("socket disconnected")
        return data

    def write(self, data: bytes) -> None:
        if self._closed:
            raise ConnectionResetError("socket closed")
        view = memoryview(data)
        while view:
            _, w, _ = select.select([], [self._sock], [], 5.0)
            if not w:
                raise TimeoutError("socket write timed out")
            n = self._sock.send(view)
            view = view[n:]

    def close(self) -> None:
        self._closed = True
        with contextlib.suppress(OSError):
            self._sock.close()


def open_link(port: str, *, baudrate: int = 115200) -> Link:
    """Open a connection to ``port`` (not ``"auto"``: resolve it first). Raises
    :class:`PortError`."""
    if port.startswith("fake:"):
        name = port[5:]
        with _fakes_lock:
            board = _fakes.get(name)
        if board is None:
            raise PortError(port, "no such fake board registered")
        from serial import SerialException

        try:
            return board.open(port)
        except SerialException as e:
            raise PortError(port, str(e)) from e
    if port.startswith("socket://"):
        hostport = port[len("socket://") :].rstrip("/")
        host, _, num = hostport.rpartition(":")
        if not host or not num.isdigit():
            raise PortError(port, "expected socket://host:port")
        return SocketLink(host, int(num))
    return _open_serial(port, baudrate)


def port_pattern(port: str) -> str:
    r"""A ``list_ports.grep`` pattern that matches ``port`` literally (``\\.\COM10`` holds
    regex syntax: unescaped it raised ``re.error`` and left the session "connecting")."""
    return f"^{re.escape(port)}$"


def _open_serial(port: str, baudrate: int) -> SerialLink:
    import serial
    from serial.tools import list_ports as lp

    try:
        ser = serial.serial_for_url(
            port,
            baudrate=baudrate,
            timeout=0.05,
            write_timeout=5,
            exclusive=True,
            do_not_open=True,
        )
        if sys.platform == "win32":
            info = (
                list(lp.grep(port_pattern(port)))
                if not port.startswith(("rfc2217:", "spy:"))
                else []
            )
            if info and getattr(info[0], "vid", None) == VID_SILICON_LABS:
                # CP210x on Windows sets DTR and RTS at different times on open, which resets
                # ESP boards; open with both cleared, then set them (as mpremote does).
                ser.dtr = False
                ser.rts = False
                ser.open()
                ser.dtr = True
                ser.rts = True
        if not ser.is_open:
            ser.open()
    except serial.SerialException as e:
        raise PortError(port, _port_reason(e)) from e
    except (OSError, ValueError) as e:
        raise PortError(port, str(e)) from e
    return SerialLink(ser)


def _port_reason(e: Exception) -> str:
    text = str(e)
    low = text.lower()
    if "access is denied" in low or "permission" in low or "busy" in low:
        return "in use by another program (close Thonny / another terminal) or no access"
    if "filenotfound" in low or "cannot find" in low or "no such file" in low:
        return "the port does not exist (board unplugged?)"
    return text
