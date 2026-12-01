"""The single-instance endpoint (platform/wininstance.py, platform/posixinstance.py).

Every test uses its own random instance id (and on Linux / macOS its own runtime folder),
so nothing here can ever reach a real editor."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000 import platform
from untitled3000.platform import IS_WINDOWS, InstanceServer, InstanceUnavailable

MAX = 1 << 20


@pytest.fixture
def rt() -> Iterator[Path | None]:
    if IS_WINDOWS:
        yield None
        return
    d = Path(tempfile.mkdtemp(prefix="u3k-", dir="/tmp"))  # short: socket paths ≤ 104 bytes
    try:
        yield d / "rt"
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def name() -> str:
    return "test" + uuid.uuid4().hex[:12]


def claim(name: str, rt: Path | None) -> InstanceServer | None:
    return platform.claim_instance(name, max_bytes=MAX, runtime_dir=rt)


def send(name: str, rt: Path | None, data: bytes, timeout: float = 2.0) -> bytes:
    return platform.send_to_instance(
        name, data, max_bytes=MAX, connect_timeout=timeout, reply_timeout=timeout, runtime_dir=rt
    )


def test_owner_answers_and_a_second_claim_fails(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    try:
        assert claim(name, rt) is None
        seen: list[bytes] = []

        def handler(data: bytes) -> bytes:
            seen.append(data)
            return b"ok " + data

        server.serve(handler)
        assert send(name, rt, b"one\n") == b"ok one\n"
        assert send(name, rt, b"two\n") == b"ok two\n"
        assert seen == [b"one\n", b"two\n"]
    finally:
        server.close()


def test_requests_made_before_serve_wait_for_it(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    try:
        threading.Timer(0.3, lambda: server.serve(lambda d: b"late\n")).start()
        assert send(name, rt, b"early\n") == b"late\n"
    finally:
        server.close()


def test_no_owner(name: str, rt: Path | None) -> None:
    with pytest.raises(InstanceUnavailable):
        send(name, rt, b"x\n", timeout=0.5)


def test_closed_owner_can_be_replaced(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    server.close()
    with pytest.raises(InstanceUnavailable):
        send(name, rt, b"x\n", timeout=0.5)
    again = claim(name, rt)
    assert again is not None
    again.close()


def test_hung_owner_times_out(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    release = threading.Event()
    try:
        server.serve(lambda d: (release.wait(5), b"too late\n")[1])
        t = time.monotonic()
        with pytest.raises(TimeoutError):
            send(name, rt, b"x\n", timeout=0.3)
        assert time.monotonic() - t < 2.0
    finally:
        release.set()
        server.close()


def test_other_instances_never_meet(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    try:
        server.serve(lambda d: b"wrong\n")
        with pytest.raises(InstanceUnavailable):
            send(name + "x", rt, b"x\n", timeout=0.5)
    finally:
        server.close()


def test_oversized_request_gets_no_answer(name: str, rt: Path | None) -> None:
    server = claim(name, rt)
    assert server is not None
    calls: list[bytes] = []
    try:
        server.serve(lambda d: (calls.append(d), b"ok\n")[1])
        with pytest.raises(OSError):
            reply = send(name, rt, b"x" * (MAX + 10), timeout=2)
            assert reply == b""  # the owner hung up without answering
            raise OSError("no answer")
        assert calls == []
    finally:
        server.close()


@pytest.mark.skipif(IS_WINDOWS, reason="Unix sockets")
def test_stale_socket_of_a_crashed_owner_is_replaced(name: str, rt: Path) -> None:
    import socket

    from untitled3000.platform import posixinstance

    d = posixinstance.runtime_dir(rt)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(d / f"{name}.sock"))  # bound, never listening, lock not held
    stale.close()
    with pytest.raises(InstanceUnavailable):
        send(name, rt, b"x\n", timeout=0.5)
    server = claim(name, rt)
    assert server is not None
    try:
        server.serve(lambda d: b"fresh\n")
        assert send(name, rt, b"x\n") == b"fresh\n"
    finally:
        server.close()


@pytest.mark.skipif(IS_WINDOWS, reason="Unix permissions")
def test_runtime_folder_is_private(rt: Path) -> None:
    from untitled3000.platform import posixinstance

    rt.mkdir(mode=0o755)
    os.chmod(rt, 0o755)
    d = posixinstance.runtime_dir(rt)
    assert (os.stat(d).st_mode & 0o777) == 0o700
    link = rt.parent / "link"
    link.symlink_to(rt)
    with pytest.raises(OSError):
        posixinstance.runtime_dir(link)


@pytest.mark.skipif(not IS_WINDOWS, reason="named pipes")
def test_pipe_name_and_dacl_are_for_this_user_only(name: str) -> None:
    import ctypes
    from ctypes import wintypes

    from untitled3000.platform import wininstance

    sid = wininstance.current_user_sid()
    assert sid.startswith("S-1-")
    pipe = wininstance.pipe_name(name)
    assert pipe.startswith(r"\\.\pipe\Untitled3000-" + sid + "-") and pipe.endswith(name)
    server = claim(name, None)
    assert server is not None
    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        h = ctypes.WinDLL("kernel32").CreateFileW
        h.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
        h.argtypes += [wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        h.restype = wintypes.HANDLE
        handle = h(pipe, 0x00020000, 0, None, 3, 0, None)  # READ_CONTROL
        assert handle and handle != wintypes.HANDLE(-1).value
        sd = wintypes.LPVOID()
        dacl = wintypes.LPVOID()
        get = advapi.GetSecurityInfo
        get.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD]
        get.argtypes += [wintypes.LPVOID] * 2 + [ctypes.POINTER(wintypes.LPVOID)] * 2
        get.argtypes += [ctypes.POINTER(wintypes.LPVOID)]
        assert get(handle, 6, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd)) == 0
        text = wintypes.LPWSTR()
        conv = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW
        conv.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD]
        conv.argtypes += [ctypes.POINTER(wintypes.LPWSTR), wintypes.LPVOID]
        assert conv(sd, 1, 4, ctypes.byref(text), None)
        # one ACE, full access, for this user only (SDDL may print a well-known alias: on
        # CI the runner is the built-in Administrator, "LA" = ...-500)
        trustee = str(text.value).removeprefix("D:P(A;;FA;;;").removesuffix(")")
        assert str(text.value) == f"D:P(A;;FA;;;{trustee})"
        assert trustee == sid or (trustee == "LA" and sid.endswith("-500"))
        ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(handle))
    finally:
        server.close()
