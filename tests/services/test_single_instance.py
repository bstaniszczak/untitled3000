"""services/single_instance.py: own the instance or hand over (temp data folders only — the
instance id comes from the data folder, so nothing here can reach a real editor)."""

from __future__ import annotations

import shutil
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000.core.instance import Reply, Request, decode_request, encode_reply
from untitled3000.platform import IS_WINDOWS
from untitled3000.services.single_instance import start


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


def test_first_start_owns_second_hands_over(tmp_path: Path, rt: Path | None) -> None:
    data = tmp_path / "data"
    first = start(data, [], runtime_dir=rt)
    assert first.kind == "owner" and first.server is not None
    got: list[Request] = []

    def handler(raw: bytes) -> bytes:
        got.append(decode_request(raw))
        return encode_reply(Reply(True))

    try:
        first.server.serve(handler)
        args = [str(tmp_path / "a.py"), str(tmp_path)]
        second = start(data, args, cwd=str(tmp_path), runtime_dir=rt)
        assert second.kind == "handed_over"
        req = got[0]
        assert req.args == args and req.cwd == str(tmp_path)
        # another data folder is another instance
        other = start(tmp_path / "other", [], runtime_dir=rt)
        assert other.kind == "owner" and other.server is not None
        other.server.close()
    finally:
        first.server.close()


def test_refused_or_hung_owner_means_separate(tmp_path: Path, rt: Path | None) -> None:
    data = tmp_path / "data"
    first = start(data, [], runtime_dir=rt)
    assert first.server is not None
    release = threading.Event()
    answers = [encode_reply(Reply(False, "busy"))]

    def handler(raw: bytes) -> bytes:
        if answers:
            return answers.pop()
        release.wait(5)
        return encode_reply(Reply(True))

    try:
        first.server.serve(handler)
        refused = start(data, [], runtime_dir=rt)
        assert (refused.kind, refused.server) == ("separate", None)
        assert "busy" in refused.reason
        hung = start(data, [], runtime_dir=rt, connect_timeout=0.3, reply_timeout=0.3)
        assert hung.kind == "separate" and "did not answer" in hung.reason
    finally:
        release.set()
        first.server.close()


def test_new_instance_and_benchmarks_never_hand_over(tmp_path: Path, rt: Path | None) -> None:
    data = tmp_path / "data"
    assert start(data, [], new_instance=True, runtime_dir=rt).kind == "separate"
    first = start(data, [], runtime_dir=rt)
    assert first.server is not None
    try:
        bench = start(data, [], hand_over=False, runtime_dir=rt)
        assert bench.kind == "separate"
    finally:
        first.server.close()
    # the owner is gone: the next start owns the instance again
    again = start(data, [], runtime_dir=rt)
    assert again.kind == "owner" and again.server is not None
    again.server.close()


def test_closing_owner_is_waited_for_then_replaced(tmp_path: Path, rt: Path | None) -> None:
    data = tmp_path / "data"
    first = start(data, [], runtime_dir=rt)
    server = first.server
    assert server is not None
    calls: list[int] = []

    def handler(raw: bytes) -> bytes:
        calls.append(1)
        threading.Timer(0.05, server.close).start()  # the process ends a moment later
        return encode_reply(Reply(False, "closing"))

    server.serve(handler)
    second = start(data, [], runtime_dir=rt)
    assert calls and second.kind == "owner" and second.server is not None
    second.server.close()
