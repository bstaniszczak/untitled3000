"""The listener of Claude Code's HTTP hooks (``core/claude_hooks.py``; asyncio, no wx).

A deliberately tiny HTTP/1.1 server: one request per connection, ``POST`` to the fixed
paths of :data:`~untitled3000.core.claude_hooks.EVENTS` only, the bearer token compared with
:func:`secrets.compare_digest`, hard caps on the header (:data:`MAX_HEADER`), the body
(:data:`MAX_BODY` — prompts can be long) and the time a client may take to send its request
(:data:`READ_TIMEOUT_S`). Answers are always empty: ``200`` (accepted — also for a body it
cannot use: a hook failing is no reason to disturb Claude Code), ``400`` (no HTTP),
``401`` (token), ``404`` (path), ``405`` (method), ``411`` (no length), ``413`` (too big).
An answer body could be put into Claude Code's context or block the prompt, so none is ever
sent. Nothing raises into the event loop.

``handle(event)`` runs on the loop thread and returns an awaitable: the ``200`` is sent once
it is done (the caller bounds the wait — Claude Code waits for the answer before it goes on).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import socket
from collections.abc import Awaitable, Callable

from untitled3000.core.claude_hooks import (
    EVENTS,
    HookEvent,
    HookPayloadError,
    parse_hook,
    split_hook_path,
)

log = logging.getLogger(__name__)

#: bytes of the request line + headers at most
MAX_HEADER = 16 * 1024
#: bytes of a request body at most
MAX_BODY = 1024 * 1024
#: seconds a client has to send its complete request
READ_TIMEOUT_S = 10.0
#: connections served at the same time at most (more are closed at once)
MAX_CONNECTIONS = 16

_REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    411: "Length Required",
    413: "Content Too Large",
}

type HookHandler = Callable[[HookEvent], Awaitable[None]]


class _Reject(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class HookServer:
    """Serves hook requests on an already bound, listening ``sock`` (see the module
    docstring). :meth:`start` / :meth:`close` run on the loop thread."""

    def __init__(self, sock: socket.socket, token: str, handle: HookHandler) -> None:
        self.sock = sock
        self.port = int(sock.getsockname()[1])
        self._token = f"Bearer {token}".encode()
        self._handle = handle
        self._server: asyncio.Server | None = None
        self._active = 0
        self.closed = False

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, sock=self.sock, limit=MAX_HEADER)

    async def close(self) -> None:
        self.closed = True
        server = self._server
        if server is None:
            with contextlib.suppress(OSError):
                self.sock.close()
            return
        server.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server.wait_closed(), 5)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._active >= MAX_CONNECTIONS or self.closed:
            writer.close()
            return
        self._active += 1
        try:
            try:
                path, body = await asyncio.wait_for(self._read(reader), READ_TIMEOUT_S)
            except _Reject as r:
                await _answer(writer, r.status)
                return
            except TimeoutError, asyncio.IncompleteReadError, ConnectionError:
                return
            except asyncio.LimitOverrunError, ValueError:  # header over the limit
                await _answer(writer, 413)
                return
            try:
                event = parse_hook(path, body)
            except HookPayloadError as e:
                log.warning("Claude Code hook %s: ignored a request: %s", path, e)
                await _answer(writer, 200)
                return
            try:
                await self._handle(event)
            except Exception:
                log.exception("Claude Code hook %s failed", path)
            await _answer(writer, 200)
        except Exception:
            log.exception("Claude Code hook listener: a request failed")
        finally:
            self._active -= 1
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _read(self, reader: asyncio.StreamReader) -> tuple[str, bytes]:
        head = await reader.readuntil(b"\r\n\r\n")
        try:
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ")
        except ValueError:
            raise _Reject(400) from None
        if not version.startswith("HTTP/1."):
            raise _Reject(400)
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            name, sep, value = line.partition(":")
            if not sep:
                raise _Reject(400)
            headers[name.strip().lower()] = value.strip()
        path = target.split("?", 1)[0]
        if split_hook_path(path)[0] not in EVENTS:
            raise _Reject(404)
        if method != "POST":
            raise _Reject(405)
        given = headers.get("authorization", "").encode("latin-1")
        if not secrets.compare_digest(given, self._token):
            log.warning("Claude Code hook listener: refused a request without the right token")
            raise _Reject(401)
        if "chunked" in headers.get("transfer-encoding", "").lower():
            return path, await _read_chunked(reader)
        length = headers.get("content-length")
        if length is None:
            raise _Reject(411)
        if not length.isdigit():
            raise _Reject(400)
        if int(length) > MAX_BODY:
            raise _Reject(413)
        return path, await reader.readexactly(int(length))


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    body = bytearray()
    while True:
        size_line = (await reader.readuntil(b"\r\n")).split(b";", 1)[0].strip()
        try:
            size = int(size_line, 16)
        except ValueError:
            raise _Reject(400) from None
        if size < 0 or len(body) + size > MAX_BODY:
            raise _Reject(413)
        if size == 0:
            while (await reader.readuntil(b"\r\n")) != b"\r\n":  # trailers
                pass
            return bytes(body)
        body += await reader.readexactly(size)
        if await reader.readexactly(2) != b"\r\n":
            raise _Reject(400)


async def _answer(writer: asyncio.StreamWriter, status: int) -> None:
    head = f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    with contextlib.suppress(Exception):
        writer.write(head.encode("ascii"))
        await writer.drain()
