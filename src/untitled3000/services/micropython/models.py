"""Result dataclasses of the MicroPython service (immutable, safe to pass between threads)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from untitled3000.core.mpy_traceback import MpyTraceback

# Port name (MicroPython source tree ``ports/<name>``) for a ``sys.platform`` value.
_PLATFORM_TO_PORT: dict[str, str] = {
    "pyboard": "stm32",
    "rp2": "rp2",
    "esp32": "esp32",
    "esp8266": "esp8266",
    "samd": "samd",
    "nrf": "nrf",
    "mimxrt": "mimxrt",
    "renesas-ra": "renesas-ra",
    "zephyr": "zephyr",
    "webassembly": "webassembly",
    "linux": "unix",
    "darwin": "unix",
    "win32": "windows",
    "cc3200": "cc3200",
    "qemu": "qemu",
}


@dataclass(frozen=True, slots=True)
class PortInfo:
    """A serial port as found by discovery (``ports.list_ports``)."""

    device: str  # what to pass as ``micropython.port``: "COM5", "/dev/ttyACM0", "fake:demo"
    description: str
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    manufacturer: str | None = None
    product: str | None = None
    hwid: str = ""
    board: str | None = None  # guessed board family from VID/PID ("Raspberry Pi RP2", ...)
    score: int = 0  # 0 = unknown / not USB, 100 = MicroPython's own VID

    @property
    def likely_micropython(self) -> bool:
        """USB IDs of MicroPython boards or USB-UART bridges used on them."""
        return self.score >= 50

    @property
    def usb_id(self) -> str:
        """``"2e8a:0005"`` or ``""``."""
        if self.vid is None or self.pid is None:
            return ""
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def label(self) -> str:
        """One line for a port picker: ``COM5 — Raspberry Pi RP2 (2e8a:0005)``."""
        what = self.board or self.product or self.description or ""
        parts = [self.device]
        if what and what != self.device:
            parts.append(f"— {what}")
        if self.usb_id:
            parts.append(f"({self.usb_id})")
        return " ".join(parts)


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """What the board says about itself (``sys.implementation``, ``os.uname()``)."""

    implementation: str  # "micropython" (or "circuitpython")
    version: tuple[int, int, int]  # sys.implementation.version[:3]
    machine: str  # "Raspberry Pi Pico W with RP2040"
    platform: str  # sys.platform: "rp2", "esp32", "pyboard", ...
    sys_version: str = ""  # sys.version: "3.4.0; MicroPython v1.24.0 on 2024-10-25"
    sysname: str = ""  # os.uname().sysname
    nodename: str = ""
    release: str = ""  # os.uname().release ("1.24.0")
    uname_version: str = ""  # os.uname().version ("v1.24.0 on 2024-10-25 (GNU 13.2.1) MinSizeRel")
    has_hashlib: bool = False  # hashlib.sha256 available (sync compares hashes)
    mpy: int | None = None  # sys.implementation._mpy
    unique_id: str = ""  # machine.unique_id() in hex ("" when the port has none)

    @property
    def version_str(self) -> str:
        return ".".join(str(v) for v in self.version)

    @property
    def port_name(self) -> str:
        """MicroPython port (``stm32`` for a pyboard, else usually ``sys.platform``)."""
        return _PLATFORM_TO_PORT.get(self.platform, self.platform)

    @property
    def summary(self) -> str:
        """``MicroPython 1.24.0 — Raspberry Pi Pico W with RP2040`` (status bar)."""
        name = "MicroPython" if self.implementation == "micropython" else self.implementation
        return f"{name} {self.version_str} — {self.machine}" if self.machine else name


@dataclass(frozen=True, slots=True)
class RemoteEntry:
    """A file or directory on the board. ``path`` is absolute (``/lib/foo.py``)."""

    path: str
    is_dir: bool
    size: int = 0
    mtime: int | None = None  # seconds in the board's epoch (often meaningless: no RTC)

    @property
    def name(self) -> str:
        return self.path.rstrip("/").rsplit("/", 1)[-1] or "/"


@dataclass(frozen=True, slots=True)
class ExecResult:
    """Raw outcome of executing code in the raw REPL."""

    stdout: bytes
    stderr: bytes  # the traceback, empty when the code finished normally
    interrupted: bool = False  # stopped with Ctrl+C (``interrupt()`` / cancel / timeout)
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return not self.stderr


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of :meth:`DeviceSession.run`.

    ``stdout`` keeps at most the last :data:`~untitled3000.services.micropython.session.
    RUN_OUTPUT_KEEP` characters (everything was streamed as :class:`OutputEvent`).
    ``traceback`` is parsed from ``stderr`` with frames mapped to local files.
    """

    stdout: str
    stderr: str
    interrupted: bool = False
    timed_out: bool = False
    duration: float = 0.0
    traceback: MpyTraceback | None = None
    local_path: Path | None = None  # the file that was run (``<stdin>`` frames point here)

    @property
    def ok(self) -> bool:
        return not self.stderr and not self.interrupted


@dataclass(frozen=True, slots=True)
class SyncFailure:
    path: str  # project-relative path ("lib/foo.py")
    error: str


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Outcome of :meth:`DeviceSession.apply_sync`."""

    uploaded: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    created_dirs: tuple[str, ...] = ()
    failed: tuple[SyncFailure, ...] = ()
    cancelled: bool = False
    bytes_sent: int = 0
    duration: float = 0.0
    skipped: tuple[str, ...] = field(default=())  # not attempted (after cancel)

    @property
    def ok(self) -> bool:
        return not self.failed and not self.cancelled
