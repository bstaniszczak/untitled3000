"""The raw REPL client (blocking) against the fake board."""

from __future__ import annotations

import threading
import time

import pytest

from untitled3000.services.micropython import ops, rawrepl
from untitled3000.services.micropython.errors import (
    DeviceDisconnected,
    DeviceTimeout,
    OperationCancelled,
    RemoteError,
    RemoteOSError,
)
from untitled3000.services.micropython.fake import FakeBoard
from untitled3000.services.micropython.rawrepl import RawRepl


def _repl(board: FakeBoard) -> RawRepl:
    r = RawRepl(board.open())
    r.enter()
    return r


def test_enter_exec_exit(board: FakeBoard) -> None:
    r = RawRepl(board.open())
    skipped = r.enter()
    assert r.in_raw and board.mode == "raw"
    assert b"raw REPL" not in skipped
    assert r.exec("print(6*7)") == b"42\r\n"
    assert r.exec("x = 5") == b""
    banner = r.exit()
    assert b"MicroPython v1.24.0" in banner and banner.endswith(b">>> ")
    assert not r.in_raw
    time.sleep(0.05)
    assert board.mode == "friendly"


def test_exception_is_remote_error(board: FakeBoard) -> None:
    r = _repl(board)
    with pytest.raises(RemoteError) as ei:
        r.exec("import sensor\nsensor.read(0)", context="test")
    assert ei.value.exc_type == "ZeroDivisionError"
    assert 'File "/lib/sensor.py", line 2, in read' in ei.value.traceback
    assert str(ei.value).startswith("test: ZeroDivisionError")
    with pytest.raises(RemoteOSError) as eo:
        r.exec("open('/nope.txt')")
    assert eo.value.not_found and eo.value.errno_name == "ENOENT"
    # the session is still usable
    assert r.eval("1 + 1") == 2


def test_raw_paste_with_flow_control(board: FakeBoard) -> None:
    r = _repl(board)
    code = "\n".join(f"v{i} = {i}" for i in range(400)) + "\nprint(v399)"
    assert len(code) > 10 * 128  # several raw-paste windows
    assert r.exec(code) == b"399\r\n"
    assert r.use_raw_paste
    assert board.executed[-1] == code


def test_old_firmware_without_raw_paste() -> None:
    with FakeBoard(raw_paste=False) as b:
        r = _repl(b)
        assert r.exec("print('classic')") == b"classic\r\n"
        assert not r.use_raw_paste
        long = "x = " + repr("y" * 2000) + "\nprint(len(x))"
        assert r.exec(long) == b"2000\r\n"


def test_follow_stop_interrupts_program(board: FakeBoard) -> None:
    r = _repl(board)
    stop = threading.Event()
    chunks: list[bytes] = []
    r.send(b"import time\nprint('start')\nwhile True:\n    time.sleep(0.01)\n")
    threading.Timer(0.2, stop.set).start()
    res = r.follow(on_stdout=chunks.append, idle_timeout=None, stop=stop.is_set)
    assert res.interrupted and not res.timed_out
    assert b"start" in b"".join(chunks)
    assert b"KeyboardInterrupt" in res.stderr
    # busy loop without any call: interrupted by the line tracer
    r.send(b"while True:\n    pass\n")
    res = r.follow(idle_timeout=None, deadline=time.monotonic() + 0.2)
    assert res.interrupted and res.timed_out
    assert r.exec("print('alive')") == b"alive\r\n"


def test_soft_reset_clears_globals(board: FakeBoard) -> None:
    r = _repl(board)
    r.exec("keep = 1")
    r.soft_reset_raw()
    assert board.soft_resets == 1
    with pytest.raises(RemoteError) as ei:
        r.exec("print(keep)")
    assert ei.value.exc_type == "NameError"
    r.enter(soft_reset=True)  # already raw: Ctrl+C, Ctrl+A, then the reset
    assert board.soft_resets == 2
    assert r.exec("print('fresh')") == b"fresh\r\n"


def test_disconnect_mid_operation(board: FakeBoard) -> None:
    r = _repl(board)
    r.send(b"while True:\n    pass\n")
    threading.Timer(0.1, board.unplug).start()
    with pytest.raises(DeviceDisconnected):
        r.follow(idle_timeout=None)
    with pytest.raises(DeviceDisconnected):
        r.write(b"\x03")


def test_cancel_and_timeouts(board: FakeBoard) -> None:
    r = _repl(board)
    r.cancel = threading.Event()
    r.cancel.set()
    with pytest.raises(OperationCancelled):
        r.read_until(b"never", timeout=1)
    r.cancel = None
    with pytest.raises(DeviceTimeout):
        r.read_until(b"never", timeout=0.05)
    with pytest.raises(DeviceTimeout):
        r.read_exact(1000, timeout=0.05)


class _Silent:
    """A link to something that is not a MicroPython board."""

    def read_some(self, timeout: float) -> bytes:
        time.sleep(min(timeout, 0.01))
        return b""

    def write(self, data: bytes) -> None:
        pass

    def close(self) -> None:
        pass


def test_not_a_board_times_out() -> None:
    r = RawRepl(_Silent())
    t = time.monotonic()
    with pytest.raises(DeviceTimeout, match="raw REPL"):
        r.enter(timeout=0.1)
    assert time.monotonic() - t < 2


def test_literal_lines() -> None:
    assert rawrepl.literal_lines(b"(1, 'a')\r\n\r\nb'\\x00'\r\n") == [(1, "a"), b"\x00"]


def test_ops_round_trip(board: FakeBoard) -> None:
    r = _repl(board)
    data = bytes(range(256)) * 9 + b"\x03\x04\r\n"
    progress: list[tuple[int, int]] = []
    ops.mkdir(r, "/d/e", parents=True)
    ops.mkdir(r, "/d/e", parents=True)  # exists: fine with parents
    with pytest.raises(RemoteOSError) as ei:
        ops.mkdir(r, "/d")
    assert ei.value.exists
    ops.write_file(r, "/d/e/zażółć.bin", data, progress=lambda d, t: progress.append((d, t)))
    assert progress[-1] == (len(data), len(data))
    assert board.fs.get("/d/e/zażółć.bin") == data
    assert ops.read_file(r, "/d/e/zażółć.bin") == data
    assert ops.stat(r, "/d/e/zażółć.bin") is not None
    assert ops.stat(r, "/missing") is None
    names = [e.name for e in ops.listdir(r, "/d/e")]
    assert names == ["zażółć.bin"]
    walked = [(e.path, e.is_dir) for e in ops.walk(r, "/d")]
    assert walked == [("/d/e", True), ("/d/e/zażółć.bin", False)]
    ops.rename(r, "/d/e/zażółć.bin", "/d/moved.bin")
    hashes = ops.hash_files(r, ["/d/moved.bin", "/nope"])
    import hashlib

    assert hashes == {"/d/moved.bin": hashlib.sha256(data).digest(), "/nope": None}
    with pytest.raises(RemoteError):
        ops.remove(r, "/d")  # not empty
    ops.remove(r, "/d", recursive=True)
    assert not any(p.startswith("/d") for p in board.fs.snapshot())
    with pytest.raises(RemoteError):
        ops.remove(r, "/", recursive=True)


def test_probe(board: FakeBoard) -> None:
    info = ops.probe(_repl(board))
    assert info.implementation == "micropython"
    assert info.version == (1, 24, 0)
    assert info.platform == "rp2" and info.port_name == "rp2"
    assert info.machine == "Raspberry Pi Pico with RP2040"
    assert info.has_hashlib
    assert info.unique_id == "deadbeef0001"  # machine.unique_id()
    assert info.summary == "MicroPython 1.24.0 — Raspberry Pi Pico with RP2040"
    with FakeBoard(has_hashlib=False, platform="pyboard", machine="PYBv1.1 with STM32F405RG") as b:
        info = ops.probe(_repl(b))
        assert not info.has_hashlib and info.port_name == "stm32"
    with FakeBoard(unique_id=b"\x01\x02") as b:
        assert ops.probe(_repl(b)).unique_id == "0102"


class _Chatty:
    """A board whose program keeps printing and ignores Ctrl+C (review D-13)."""

    def __init__(self) -> None:
        self.sent = 0

    def read_some(self, timeout: float) -> bytes:
        time.sleep(0.001)
        self.sent += 16384
        return b"still printing...\r\n" * 862  # ~16 KiB

    def write(self, data: bytes) -> None:
        pass

    def close(self) -> None:
        pass


def test_a_board_that_keeps_printing_does_not_hang_enter() -> None:
    link = _Chatty()
    r = RawRepl(link)
    t = time.monotonic()
    with pytest.raises(DeviceTimeout, match="raw REPL"):
        r.enter(timeout=0.2)
    took = time.monotonic() - t
    assert took < 2 * (rawrepl.wait_limit(0.2) + rawrepl.wait_limit(0.4))
    assert link.sent > rawrepl.MAX_SEARCH_BUFFER  # it really flooded us
    assert len(r.buf) <= rawrepl.MAX_SEARCH_BUFFER


def test_read_until_and_read_exact_have_an_absolute_limit() -> None:
    r = RawRepl(_Chatty())
    t = time.monotonic()
    with pytest.raises(DeviceTimeout, match="kept sending"):
        r.read_until(b"never", timeout=0.1)
    assert time.monotonic() - t < 2 * rawrepl.wait_limit(0.1)
    assert len(r.buf) <= rawrepl.MAX_SEARCH_BUFFER


def test_wait_limit() -> None:
    assert rawrepl.wait_limit(0.2) == pytest.approx(2.2)
    assert rawrepl.wait_limit(10.0) == pytest.approx(30.0)
