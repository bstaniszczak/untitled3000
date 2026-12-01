"""The running editor's request handling (ui/instance_requests.py) without a window: a
fake dispatcher stands in for the GUI thread."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.instance import Reply, Request, decode_reply, encode_request
from untitled3000.ui import instance_requests
from untitled3000.ui.instance_requests import InstanceRequests


class FakeDispatcher:
    def __init__(self, run: bool = True) -> None:
        self.run = run
        self.queue: list[Callable[[], None]] = []

    def post(self, fn: Callable[[], None]) -> None:
        if self.run:
            fn()
        else:
            self.queue.append(fn)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[Path], list[Path]]]:
    calls: list[tuple[list[Path], list[Path]]] = []
    monkeypatch.setattr(instance_requests, "open_in", lambda f, d, fi: calls.append((d, fi)))
    monkeypatch.setattr(instance_requests, "bring_forward", lambda f: None)
    return calls


def _request(tmp_path: Path, *args: Path) -> bytes:
    return encode_request(Request(str(tmp_path), [str(a) for a in args]))


def test_folders_and_files_are_opened(tmp_path: Path, opened: list[Any]) -> None:
    (tmp_path / "proj").mkdir()
    req = _request(tmp_path, tmp_path / "proj", tmp_path / "a.py", tmp_path / "new.txt")
    handler = InstanceRequests(FakeDispatcher(), lambda: object())  # type: ignore[arg-type]
    assert decode_reply(handler.handle(req)) == Reply(True)
    assert opened == [([tmp_path / "proj"], [tmp_path / "a.py", tmp_path / "new.txt"])]


def test_bad_request_is_refused(opened: list[Any]) -> None:
    handler = InstanceRequests(FakeDispatcher(), lambda: object())  # type: ignore[arg-type]
    reply = decode_reply(handler.handle(b'{"v": 1, "cwd": "relative"}\n'))
    assert not reply.ok and "absolute" in reply.error
    assert opened == []


def test_busy_gui_withdraws_the_request(tmp_path: Path, opened: list[Any]) -> None:
    # the GUI thread does not run posted work in time: the sender is told "busy" and opens
    # its own window — the request must then never run here as well
    disp = FakeDispatcher(run=False)
    handler = InstanceRequests(disp, lambda: object(), timeout=0.1)  # type: ignore[arg-type]
    reply = decode_reply(handler.handle(_request(tmp_path, tmp_path / "a.py")))
    assert reply == Reply(False, "busy")
    for fn in disp.queue:  # the GUI thread wakes up later
        fn()
    assert opened == []


def test_gui_taking_the_request_late_still_counts(tmp_path: Path, opened: list[Any]) -> None:
    disp = FakeDispatcher(run=False)
    handler = InstanceRequests(disp, lambda: object(), timeout=5)  # type: ignore[arg-type]
    threading.Timer(0.1, lambda: [fn() for fn in disp.queue]).start()
    reply = decode_reply(handler.handle(_request(tmp_path, tmp_path / "a.py")))
    assert reply.ok and opened == [([], [tmp_path / "a.py"])]


def test_split_paths_never_raises(tmp_path: Path) -> None:
    weird = os.path.join(str(tmp_path), "x" * 300, "y")
    folders, files = instance_requests.split_paths(Request(str(tmp_path), [str(tmp_path), weird]))
    assert folders == [tmp_path] and files == [Path(weird)]


def test_closing_window_asks_the_sender_to_retry(tmp_path: Path, opened: list[Any]) -> None:
    handler = InstanceRequests(FakeDispatcher(), lambda: None)  # type: ignore[arg-type]
    reply = decode_reply(handler.handle(_request(tmp_path, tmp_path / "a.py")))
    assert reply == Reply(False, "closing") and opened == []


def test_request_opens_folder_and_files_in_the_window(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the real window, the real dispatcher; the request comes from another thread
    from tests.ui.conftest import pump, wait_project
    from untitled3000.core.paths import normalize_path

    monkeypatch.setattr(instance_requests, "bring_forward", lambda f: None)  # quiet tests
    proj = tmp_path / "proj"
    proj.mkdir()
    f = tmp_path / "handed.txt"
    f.write_bytes(b"from another start\n")
    handler = InstanceRequests(u3k.app.dispatcher, lambda: u3k)
    replies: list[bytes] = []
    worker = threading.Thread(
        target=lambda: replies.append(handler.handle(_request(tmp_path, proj, f)))
    )
    worker.start()
    assert pump(lambda: bool(replies), timeout=6)
    worker.join()
    assert decode_reply(replies[0]).ok
    wait_project(u3k)
    assert u3k.project_root == normalize_path(proj)
    assert pump(lambda: u3k.find_view(normalize_path(f)) is not None)
