"""Spike: how to drive a MicroPython board — mpremote CLI subprocesses, mpremote's
Python transport in-process, or our own DeviceSession? Measured against the fake board
served over TCP (socket://), so all three talk to the same "firmware".

    uv run python spikes/mpy_transport_bench.py

The fake board runs in this process (threads), which adds the same overhead to every
variant; absolute numbers on real USB-CDC / UART hardware differ, relative ones hold.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from untitled3000.services.micropython import DeviceSession  # noqa: E402
from tests.fake_micropython import FakeBoard, FakeDeviceServer  # noqa: E402

N = 5
DATA = bytes(range(256)) * 256  # 64 KiB


def timed(fn, n: int = N) -> float:
    xs = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        xs.append(time.perf_counter() - t)
    return statistics.median(xs)


def mpremote_cli(url: str, tmp: Path) -> dict[str, float]:
    exe = shutil.which("mpremote", path=str(Path(sys.executable).parent)) or "mpremote"
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    def run(*args: str) -> None:
        subprocess.run(
            [exe, "connect", url, "resume", *args],
            check=True,
            capture_output=True,
            creationflags=flags,
        )

    src = tmp / "blob.bin"
    src.write_bytes(DATA)
    return {
        "ls": timed(lambda: run("fs", "ls", ":")),
        "exec print": timed(lambda: run("exec", "print(1)")),
        "upload 64K": timed(lambda: run("fs", "cp", "-f", str(src), ":blob.bin"), 3),
        "download 64K": timed(lambda: run("fs", "cp", ":blob.bin", str(tmp / "back.bin")), 3),
    }


def mpremote_inprocess(url: str) -> dict[str, float]:
    from mpremote.transport_serial import SerialTransport

    t = SerialTransport(url, baudrate=115200)
    t0 = time.perf_counter()
    t.enter_raw_repl(soft_reset=False)
    enter = time.perf_counter() - t0
    res = {
        "connect+raw": enter,
        "ls": timed(lambda: t.fs_listdir("/"), 20),
        "exec print": timed(lambda: t.exec("print(1)"), 20),
        "upload 64K": timed(lambda: t.fs_writefile("/blob.bin", DATA), 3),
        "download 64K": timed(lambda: t.fs_readfile("/blob.bin"), 3),
    }
    t.exit_raw_repl()
    t.close()
    return res


def ours(url: str) -> dict[str, float]:
    async def main() -> dict[str, float]:
        s = DeviceSession(url)
        t0 = time.perf_counter()
        await s.connect()
        connect = time.perf_counter() - t0

        async def atimed(make, n: int) -> float:
            xs = []
            for _ in range(n):
                t = time.perf_counter()
                await make()
                xs.append(time.perf_counter() - t)
            return statistics.median(xs)

        res = {
            "connect+probe": connect,
            "ls": await atimed(lambda: s.listdir("/"), 20),
            "exec print": await atimed(lambda: s.exec("print(1)"), 20),
            "upload 64K": await atimed(lambda: s.write_file("/blob.bin", DATA), 3),
            "download 64K": await atimed(lambda: s.read_file("/blob.bin"), 3),
        }
        await s.disconnect()
        return res

    return asyncio.run(main())


def main() -> None:
    os.environ.setdefault("U3K_HOME", tempfile.mkdtemp())
    board = FakeBoard()
    with FakeDeviceServer(board) as server, tempfile.TemporaryDirectory() as tmp:
        url = server.url
        rows = {
            "mpremote CLI (subprocess per command)": mpremote_cli(url, Path(tmp)),
            "mpremote SerialTransport (in-process)": mpremote_inprocess(url),
            "DeviceSession (in-process, device thread)": ours(url),
        }
    board.close()
    for name, r in rows.items():
        print(name)
        for k, v in r.items():
            print(f"    {k:14s} {v * 1000:8.1f} ms")


if __name__ == "__main__":
    main()
