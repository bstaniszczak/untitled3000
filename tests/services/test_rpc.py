"""services/rpc: the pending-request map and the stream transport, without processes (an
in-memory StreamReader and a recording writer stand in for the pipes / the socket)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, cast

import pytest

from untitled3000.services.rpc import PendingRequests, StreamTransport


def _run[R](coro: Coroutine[Any, Any, R]) -> R:
    return asyncio.run(asyncio.wait_for(coro, 10))


# == PendingRequests ==========================================================================
def test_pending_resolve_reject_and_unknown_ids() -> None:
    async def scenario() -> None:
        p = PendingRequests[int]()
        a, b = p.add(1), p.add(2)
        assert len(p) == 2 and 1 in p
        p.resolve(1, "one")
        p.reject(2, ValueError("two"))
        p.resolve(3, "nobody waits")  # ignored
        p.reject(1, ValueError("late"))  # already answered: ignored
        assert await p.wait(1, a, None, lambda: None) == "one"
        with pytest.raises(ValueError, match="two"):
            await p.wait(2, b, 1.0, lambda: None)
        assert len(p) == 0

    _run(scenario())


def test_pending_timeout_and_cancel_abandon_the_request_once() -> None:
    async def scenario() -> None:
        p = PendingRequests[str]()
        abandoned: list[str] = []
        fut = p.add("t")
        with pytest.raises(TimeoutError):
            await p.wait("t", fut, 0.05, lambda: abandoned.append("t"))
        assert "t" not in p
        fut = p.add("c")
        task = asyncio.create_task(p.wait("c", fut, None, lambda: abandoned.append("c")))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert abandoned == ["t", "c"] and len(p) == 0
        p.resolve("c", "late")  # dropped

    _run(scenario())


def test_pending_fail_all_fails_every_waiter_without_abandoning() -> None:
    async def scenario() -> None:
        p = PendingRequests[int]()
        abandoned: list[int] = []
        futs = [p.add(i) for i in range(3)]
        waits = [
            asyncio.create_task(p.wait(i, f, 5.0, lambda i=i: abandoned.append(i)))
            for i, f in enumerate(futs)
        ]
        await asyncio.sleep(0.01)
        err = ConnectionError("gone")
        p.fail_all(err)
        results = await asyncio.gather(*waits, return_exceptions=True)
        assert all(r is err for r in results)
        assert abandoned == [] and len(p) == 0

    _run(scenario())


# == StreamTransport ==========================================================================
class LineCodec:
    """A toy sans-IO connection: one message per ``\\n``-terminated line."""

    def __init__(self) -> None:
        self.buf = b""
        self.out = bytearray()
        self.fail: BaseException | None = None

    def receive(self, data: bytes) -> list[str]:
        if self.fail is not None:
            raise self.fail
        self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        return [ln.decode() for ln in lines]

    def data_to_send(self) -> bytes:
        data = bytes(self.out)
        self.out.clear()
        return data


class RecordingWriter:
    def __init__(self) -> None:
        self.written = bytearray()
        self.closing = False
        self.closed = False
        self.error: BaseException | None = None

    def write(self, data: bytes) -> None:
        if self.error is not None:
            raise self.error
        self.written += data

    def is_closing(self) -> bool:
        return self.closing

    def close(self) -> None:
        self.closed = self.closing = True

    async def wait_closed(self) -> None:
        pass


class Harness:
    def __init__(self, **kw: Any) -> None:
        self.codec = LineCodec()
        self.got: list[str] = []
        self.eofs: list[bool] = []
        self.reader = asyncio.StreamReader()
        self.writer = RecordingWriter()
        self.io = StreamTransport[str](
            "peer",
            self.codec,
            self.dispatch,
            self.on_eof,
            logger=logging.getLogger("test.rpc"),
            task_prefix="test",
            **kw,
        )
        self.io.open_socket(self.reader, cast(asyncio.StreamWriter, self.writer))

    def dispatch(self, msg: str) -> None:
        self.got.append(msg)
        self.codec.out += f"ack {msg}\n".encode()  # a handler answering: flushed after the chunk

    async def on_eof(self) -> None:
        self.eofs.append(self.io.at_eof)

    async def until_eof(self) -> None:
        while not self.eofs:
            await asyncio.sleep(0.005)


def test_transport_dispatches_flushes_and_reports_eof_once() -> None:
    async def scenario() -> Harness:
        h = Harness()
        assert h.io.opened and not h.io.at_eof
        h.reader.feed_data(b"a\nb")
        h.reader.feed_data(b"\n")
        await asyncio.sleep(0.02)
        assert h.got == ["a", "b"]
        h.codec.out += b"request\n"
        h.io.flush()
        h.reader.feed_eof()
        await h.until_eof()
        h.codec.out += b"after eof\n"
        h.io.flush()  # dropped
        await h.io.close()
        return h

    h = _run(scenario())
    assert bytes(h.writer.written) == b"ack a\nack b\nrequest\n"
    assert h.eofs == [True] and h.writer.closed
    assert h.io.stderr_tail == [] and h.io.proc is None


def test_transport_reader_failure_is_logged_and_ends_the_stream(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> Harness:
        h = Harness(kill_on_reader_error=True)  # no process: nothing to kill
        h.codec.fail = RuntimeError("bug")
        h.reader.feed_data(b"x\n")
        await h.until_eof()
        await h.io.close()
        return h

    with caplog.at_level(logging.DEBUG, logger="test.rpc"):
        h = _run(scenario())
    assert h.eofs == [True]
    rec = next(r for r in caplog.records if r.name == "test.rpc")
    assert rec.levelno == logging.ERROR and rec.getMessage() == "peer: reader failed"


@pytest.mark.parametrize("quiet", [True, False])
def test_transport_connection_errors_are_quiet_only_when_asked(
    quiet: bool, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> Harness:
        h = Harness(quiet_connection_errors=quiet)
        h.codec.fail = ConnectionResetError("reset")
        h.reader.feed_data(b"x\n")
        await h.until_eof()
        await h.io.close()
        return h

    with caplog.at_level(logging.DEBUG, logger="test.rpc"):
        h = _run(scenario())
    assert h.eofs == [True]
    rec = next(r for r in caplog.records if r.name == "test.rpc")
    if quiet:
        assert rec.levelno == logging.DEBUG
        assert rec.getMessage() == "peer: connection lost: ConnectionResetError('reset')"
    else:
        assert rec.levelno == logging.ERROR and rec.getMessage() == "peer: reader failed"


def test_transport_write_errors_and_a_closing_stream_drop_the_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> Harness:
        h = Harness()
        h.writer.error = OSError("broken pipe")
        h.codec.out += b"one\n"
        h.io.flush()
        h.writer.error = None
        h.writer.closing = True
        h.codec.out += b"two\n"
        h.io.flush()
        h.writer.closing = False
        h.codec.out += b"three\n"
        h.io.flush()
        h.reader.feed_eof()
        await h.io.close()
        return h

    with caplog.at_level(logging.DEBUG, logger="test.rpc"):
        h = _run(scenario())
    assert bytes(h.writer.written) == b"three\n"  # nothing is kept for a later flush
    msgs = [r.getMessage() for r in caplog.records if r.name == "test.rpc"]
    assert msgs == ["peer: write failed: OSError('broken pipe')"]


def test_transport_close_cancels_a_reader_that_does_not_end() -> None:
    async def scenario() -> Harness:
        h = Harness()
        await h.io.close()  # the reader never sees EOF: cancelled after the grace period
        return h

    h = _run(scenario())
    assert h.eofs == [] and h.writer.closed
