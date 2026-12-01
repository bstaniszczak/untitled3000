"""Single instance: the message a second start sends to the running editor (wx-free).

One editor process per user and data folder owns the *instance* (a local endpoint only
that user can reach — ``platform/instance.py``). A second start without ``--new-instance``
does not open a window: it sends its command line to the owner and exits.

Wire format (contract — bump :data:`PROTOCOL_VERSION` for incompatible changes): one UTF-8
JSON object per connection, terminated by ``\\n``, at most :data:`MAX_MESSAGE_BYTES`::

    request  {"v": 1, "cwd": "<absolute>", "args": ["<absolute path>", …], "flags": {}}
    reply    {"v": 1, "ok": true}
             {"v": 1, "ok": false, "error": "<why>"}     ("busy", "closing", a protocol error)

``args`` are the files and folders of the command line, made absolute against the sender's
working folder (``cwd``) *before* sending — the owner runs in another folder. ``flags`` is
an object for later options (unknown keys are ignored); version 1 defines none. A request
with a newer ``v`` is refused with ``ok: false`` (the sender then starts on its own).
``error: "closing"`` — the owner's window is closing: the sender tries again shortly (and
owns the instance once that process is gone); any other error — the sender starts its own
window without the session.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1
#: Upper bound of one message (a request with a few thousand paths fits easily).
MAX_MESSAGE_BYTES = 1 << 20
#: How long a second start waits to reach the owner's endpoint (it may still be starting).
CONNECT_TIMEOUT_S = 3.0
#: How long a second start waits for the reply once connected (owner starting up + GUI).
REPLY_TIMEOUT_S = 10.0
#: How long the owner waits for its GUI thread to take a request before answering "busy".
GUI_TIMEOUT_S = 5.0


#: The ``error`` of a reply from an editor whose window is closing: the sender waits a
#: moment and tries again (it becomes the owner once that process has ended).
CLOSING = "closing"
#: The ``error`` when the owner's window did not take the request in :data:`GUI_TIMEOUT_S`.
BUSY = "busy"


class ProtocolError(ValueError):
    """A malformed, oversized or unsupported message."""


@dataclass(frozen=True, slots=True)
class Request:
    cwd: str
    args: list[str] = field(default_factory=list)
    flags: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Reply:
    ok: bool
    error: str = ""


def instance_id(data_dir: str | os.PathLike[str]) -> str:
    """A short, stable name for the instance of the editor using ``data_dir``.

    Part of the endpoint name: editors with other data folders (``U3K_HOME`` — tests,
    portable copies) never talk to each other. Case-folded on Windows."""
    from untitled3000.core.paths import path_key

    key = path_key(Path(os.path.abspath(os.fspath(data_dir))))
    return hashlib.blake2s(key.encode("utf-8"), digest_size=8).hexdigest()


def absolute_args(args: Iterable[str], cwd: str | os.PathLike[str]) -> list[str]:
    """Command-line paths made absolute against ``cwd`` (normalised, not resolved)."""
    base = os.fspath(cwd)
    return [os.path.normpath(os.path.join(base, os.path.expanduser(a))) for a in args]


def _dump(obj: dict[str, Any]) -> bytes:
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message too large ({len(data)} bytes)")
    return data


def _load(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message too large ({len(data)} bytes)")
    line = data.split(b"\n", 1)[0]
    try:
        obj = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ProtocolError(f"not a JSON message: {e}") from None
    if not isinstance(obj, dict):
        raise ProtocolError("not a JSON object")
    v = obj.get("v")
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ProtocolError(f"bad version {v!r}")
    if v > PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported version {v} (this editor speaks {PROTOCOL_VERSION})")
    return obj


def encode_request(req: Request) -> bytes:
    return _dump({"v": PROTOCOL_VERSION, "cwd": req.cwd, "args": req.args, "flags": req.flags})


def decode_request(data: bytes) -> Request:
    """Raises :class:`ProtocolError` unless ``data`` is a valid request: an absolute
    ``cwd``, ``args`` a list of absolute paths, ``flags`` an object."""
    obj = _load(data)
    cwd, args, flags = obj.get("cwd"), obj.get("args", []), obj.get("flags", {})
    if not isinstance(cwd, str) or not _is_absolute(cwd):
        raise ProtocolError("cwd must be an absolute path")
    if not isinstance(args, list) or not all(
        isinstance(a, str) and a and "\0" not in a and _is_absolute(a) for a in args
    ):
        raise ProtocolError("args must be a list of absolute paths")
    if not isinstance(flags, dict):
        raise ProtocolError("flags must be an object")
    return Request(cwd, list(args), dict(flags))


def encode_reply(reply: Reply) -> bytes:
    obj: dict[str, Any] = {"v": PROTOCOL_VERSION, "ok": reply.ok}
    if not reply.ok:
        obj["error"] = reply.error[:500]
    return _dump(obj)


def decode_reply(data: bytes) -> Reply:
    obj = _load(data)
    ok = obj.get("ok")
    if not isinstance(ok, bool):
        raise ProtocolError("reply without ok")
    err = obj.get("error", "")
    return Reply(ok, err if isinstance(err, str) else "")


def _is_absolute(p: str) -> bool:
    return os.path.isabs(p)
