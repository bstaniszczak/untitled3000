"""The fake board itself: friendly REPL behaviour and compatibility with mpremote's own
raw REPL implementation (the reference client)."""

from __future__ import annotations

import time

import pytest
from serial import SerialException

from untitled3000.services.micropython.fake import FakeBoard, FakeDeviceServer, FakeSerial
from untitled3000.services.micropython.ports import SocketLink


def _read_until(conn: FakeSerial | SocketLink, marker: bytes, timeout: float = 3.0) -> bytes:
    buf = b""
    end = time.monotonic() + timeout
    while marker not in buf:
        if time.monotonic() > end:
            raise AssertionError(f"{marker!r} not in {buf!r}")
        buf += conn.read_some(0.05)
    return buf


def test_friendly_repl_basics(board: FakeBoard) -> None:
    c = board.open()
    c.write(b"\r")
    _read_until(c, b">>> ")
    c.write(b"1+2\r")
    out = _read_until(c, b">>> ")
    assert out == b"1+2\r\n3\r\n>>> "
    c.write(b"for i in range(2):\r  print(i*10)\r\r")
    out = _read_until(c, b"10\r\n>>> ")
    assert b"... " in out
    c.write(b"abc\x7f\x7f\x7f'x'\r")  # backspaces
    assert b"'x'\r\n>>> " in _read_until(c, b"'x'\r\n>>> ")
    c.write(b"zz\r")
    out = _read_until(c, b">>> ")
    assert b"NameError" in out and b'File "<stdin>", line 1, in <module>' in out


def test_friendly_ctrl_c_paste_and_soft_reboot(board: FakeBoard) -> None:
    c = board.open()
    c.write(b"import time\r")
    _read_until(c, b">>> ")
    c.write(b"while True: time.sleep(0.01)\r\r")
    time.sleep(0.2)
    c.write(b"\x03")
    assert b"KeyboardInterrupt" in _read_until(c, b">>> ")
    c.write(b"\x05")
    _read_until(c, b"=== ")
    c.write(b"a = 2\rprint(a * 21)\r\x04")
    assert b"42\r\n" in _read_until(c, b"42\r\n")
    c.write(b"\x04")
    out = _read_until(c, b">>> ")
    assert b"MPY: soft reboot\r\nmain ran\r\nMicroPython v1.24.0" in out
    assert board.soft_resets == 1


def test_one_connection_at_a_time_and_unplug(board: FakeBoard) -> None:
    c = board.open()
    with pytest.raises(SerialException, match="in use"):
        board.open()
    board.unplug()
    with pytest.raises(SerialException):
        c.read_some(0.1)
    with pytest.raises(SerialException, match="not present"):
        board.open()
    board.plug()
    time.sleep(0.05)
    c2 = board.open()
    c2.write(b"\r")
    assert _read_until(c2, b">>> ")
    c2.close()
    board.open().close()


def test_fs_semantics(board: FakeBoard) -> None:
    fs = board.fs
    assert fs.listdir("/") == ["lib", "main.py"]
    with pytest.raises(OSError):
        fs.mkdir("/a/b")
    fs.mkdir("/a")
    fs.put("/a/x.txt", "x")
    fs.rename("/a", "/b")
    assert fs.get("/b/x.txt") == b"x" and "/a" not in fs.dirs
    with pytest.raises(OSError):
        fs.rmdir("/b")
    with fs.open("/b/t.txt", "w") as f:
        f.write("zażółć\n")
    assert fs.get("/b/t.txt") == "zażółć\n".encode()
    with fs.open("/b/t.txt", "a") as f:
        f.write("2")
    with fs.open("/b/t.txt", "r") as f:
        assert f.read() == "zażółć\n2"


def _mpremote_transport(conn: object) -> object:
    from mpremote.transport_serial import SerialTransport

    t = SerialTransport.__new__(SerialTransport)
    t.serial = conn  # pyright: ignore[reportAttributeAccessIssue]
    t.in_raw_repl = False
    t.use_raw_paste = True
    t.mounted = False
    t.is_pty = False
    t.device_name = "fake"
    return t


def test_mpremote_transport_speaks_to_the_fake(board: FakeBoard) -> None:
    """mpremote's SerialTransport is the reference implementation of the protocol."""
    t = _mpremote_transport(board.open())
    t.enter_raw_repl(soft_reset=True)  # pyright: ignore[reportAttributeAccessIssue]
    assert t.exec("print(1+1)") == b"2\r\n"  # pyright: ignore[reportAttributeAccessIssue]
    names = [e.name for e in t.fs_listdir("/")]  # pyright: ignore[reportAttributeAccessIssue]
    assert names == ["lib", "main.py"]
    data = bytes(range(256)) * 3
    t.fs_writefile("/x.bin", data)  # pyright: ignore[reportAttributeAccessIssue]
    assert t.fs_readfile("/x.bin") == data  # pyright: ignore[reportAttributeAccessIssue]
    import hashlib

    assert t.fs_hashfile("/x.bin", "sha256") == hashlib.sha256(data).digest()  # pyright: ignore[reportAttributeAccessIssue]
    assert not t.fs_exists("/nope")  # pyright: ignore[reportAttributeAccessIssue]
    t.exit_raw_repl()  # pyright: ignore[reportAttributeAccessIssue]


def test_tcp_server() -> None:
    with FakeBoard() as b, FakeDeviceServer(b) as srv:
        assert srv.url.startswith("socket://127.0.0.1:")
        link = SocketLink(srv.host, srv.port)
        link.write(b"\r")
        assert _read_until(link, b">>> ")
        link.write(b"print('tcp')\r")
        assert b"tcp\r\n" in _read_until(link, b"tcp\r\n")
        link.close()
        time.sleep(0.1)
        link2 = SocketLink(srv.host, srv.port)  # the board is free again
        link2.write(b"\r")
        assert _read_until(link2, b">>> ")
        link2.close()
