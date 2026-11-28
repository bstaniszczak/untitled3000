"""Sans-IO Debug Adapter Protocol endpoint (the client side).

DAP shares the ``Content-Length`` base framing with LSP (reused from
:mod:`untitled3000.services.lsp.jsonrpc`: :func:`encode_frame` / :class:`FrameParser`), but
its messages are not JSON-RPC::

    {"seq": 3, "type": "request",  "command": "next", "arguments": {...}}
    {"seq": 9, "type": "response", "request_seq": 3, "command": "next", "success": true,
     "body": {...}}                                   # or success false + "message" (+ body.error)
    {"seq": 10, "type": "event", "event": "stopped", "body": {...}}

Every message carries its own increasing ``seq``; a response refers to the request by
``request_seq``. The adapter may also send *reverse requests* (``runInTerminal``,
``startDebugging``) that we answer with a response.

This module never does I/O (h11 style): feed received bytes to :meth:`DapConnection.receive`,
send :meth:`DapConnection.data_to_send`. Payloads are plain JSON values.

* A response to an unknown ``request_seq`` is a :class:`ProtocolError`; one to a request that
  was given up with :meth:`DapConnection.forget` is dropped silently.
* Undecodable frames and malformed messages become :class:`ProtocolError` events (the stream
  continues with the next frame).
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import Any, TypeGuard

from untitled3000.services.lsp.jsonrpc import FrameParser, encode_frame
from untitled3000.services.lsp.jsonrpc import ProtocolError as _JsonRpcProtocolError

type JsonValue = Any

_VAR = re.compile(r"\{(\w+)\}")


class DapError(Exception):
    """A failed response (``success: false``): raised by requests.

    ``message`` is the human-readable text: the formatted ``body.error`` if the adapter sent
    one (``format`` with ``{var}`` substitution), else the response's ``message``; ``short``
    is the response's own ``message`` (often a machine id like ``"cancelled"``)."""

    def __init__(
        self,
        command: str,
        message: str,
        *,
        short: str = "",
        error: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(f"{command}: {message}" if command else message)
        self.command = command
        self.message = message
        self.short = short
        self.error = error or {}

    @property
    def show_user(self) -> bool:
        return bool(self.error.get("showUser"))

    @classmethod
    def from_response(cls, command: str, msg: dict[str, JsonValue]) -> DapError:
        short = msg.get("message")
        short = short if isinstance(short, str) else ""
        body = msg.get("body")
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            text = format_message(error)
            return cls(command, text or short or "request failed", short=short, error=error)
        return cls(command, short or "request failed", short=short)


def format_message(error: dict[str, JsonValue]) -> str:
    """A DAP ``Message`` (``{"format": "x {name}", "variables": {"name": "y"}}``) as text."""
    fmt = error.get("format")
    if not isinstance(fmt, str):
        return ""
    variables = error.get("variables")
    variables = variables if isinstance(variables, dict) else {}

    def sub(m: re.Match[str]) -> str:
        v = variables.get(m.group(1))
        return str(v) if v is not None else m.group(0)

    return _VAR.sub(sub, fmt)


@dataclass(frozen=True, slots=True)
class Response:
    """Successful response to one of *our* requests."""

    request_seq: int
    command: str
    body: JsonValue = None


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    request_seq: int
    command: str
    error: DapError


@dataclass(frozen=True, slots=True)
class Event:
    event: str
    body: JsonValue = None


@dataclass(frozen=True, slots=True)
class ReverseRequest:
    """A request *received* from the adapter (answer with :meth:`DapConnection.respond`)."""

    seq: int
    command: str
    arguments: JsonValue = None


@dataclass(frozen=True, slots=True)
class ProtocolError:
    message: str
    raw: bytes | None = None


type Message = Response | ErrorResponse | Event | ReverseRequest | ProtocolError


class DapConnection:
    """Client-side DAP state: framing, ``seq`` numbering, ``request_seq`` correlation."""

    def __init__(self) -> None:
        self._parser = FrameParser()
        self._out = bytearray()
        self._seq = itertools.count(1)
        self._pending: dict[int, str] = {}  # our request seq → command
        self._forgotten: set[int] = set()

    # -- sending ---------------------------------------------------------------------------
    def send_request(self, command: str, arguments: JsonValue = None) -> int:
        seq = next(self._seq)
        msg: dict[str, JsonValue] = {"seq": seq, "type": "request", "command": command}
        if arguments is not None:
            msg["arguments"] = arguments
        self._pending[seq] = command
        self._out += encode_frame(msg)
        return seq

    def respond(
        self,
        request: ReverseRequest,
        body: JsonValue = None,
        *,
        error: str | None = None,
    ) -> None:
        """Answer a reverse request: success with ``body``, or failure with ``error`` text."""
        msg: dict[str, JsonValue] = {
            "seq": next(self._seq),
            "type": "response",
            "request_seq": request.seq,
            "command": request.command,
            "success": error is None,
        }
        if error is not None:
            msg["message"] = error
            msg["body"] = {"error": {"id": 1, "format": error, "showUser": False}}
        elif body is not None:
            msg["body"] = body
        self._out += encode_frame(msg)

    def forget(self, seq: int) -> None:
        """Stop waiting for ``seq`` (timeout, cancel, peer died); its late response is dropped."""
        if self._pending.pop(seq, None) is not None:
            self._forgotten.add(seq)

    def data_to_send(self) -> bytes:
        data = bytes(self._out)
        self._out.clear()
        return data

    @property
    def pending_requests(self) -> dict[int, str]:
        return dict(self._pending)

    # -- receiving -------------------------------------------------------------------------
    def receive(self, data: bytes) -> list[Message]:
        out: list[Message] = []
        for body in self._parser.feed(data):
            if isinstance(body, _JsonRpcProtocolError):
                out.append(ProtocolError(body.message, body.raw))
                continue
            msg = self._classify(body)
            if msg is not None:
                out.append(msg)
        return out

    def _classify(self, msg: JsonValue) -> Message | None:
        if not isinstance(msg, dict):
            return ProtocolError(f"not a DAP message: {msg!r:.200}")
        kind = msg.get("type")
        if kind == "event":
            name = msg.get("event")
            if not isinstance(name, str):
                return ProtocolError(f"event without a name: {msg!r:.200}")
            return Event(name, msg.get("body"))
        if kind == "response":
            rseq = msg.get("request_seq")
            if not _is_int(rseq):
                return ProtocolError(f"response without request_seq: {msg!r:.200}")
            command = self._pending.pop(rseq, None)
            if command is None:
                if rseq in self._forgotten:
                    self._forgotten.discard(rseq)
                    return None
                return ProtocolError(f"response for unknown request_seq {rseq!r}")
            if msg.get("success") is True:
                return Response(rseq, command, msg.get("body"))
            return ErrorResponse(rseq, command, DapError.from_response(command, msg))
        if kind == "request":
            seq, command = msg.get("seq"), msg.get("command")
            if not _is_int(seq) or not isinstance(command, str):
                return ProtocolError(f"malformed request: {msg!r:.200}")
            return ReverseRequest(seq, command, msg.get("arguments"))
        return ProtocolError(f"not a DAP message: {msg!r:.200}")


def _is_int(v: object) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)
