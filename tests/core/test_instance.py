from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from untitled3000.core.instance import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ProtocolError,
    Reply,
    Request,
    absolute_args,
    decode_reply,
    decode_request,
    encode_reply,
    encode_request,
    instance_id,
)
from untitled3000.platform import IS_WINDOWS


def _abs(*parts: str) -> str:
    return str(Path(os.path.abspath(os.sep)).joinpath(*parts))


def test_request_round_trip() -> None:
    req = Request(_abs("work"), [_abs("work", "zażółć.py"), _abs("proj")], {})
    data = encode_request(req)
    assert data.endswith(b"\n") and data.count(b"\n") == 1
    assert json.loads(data) == {"v": 1, "cwd": req.cwd, "args": req.args, "flags": {}}
    assert decode_request(data) == req


def test_reply_round_trip() -> None:
    assert decode_reply(encode_reply(Reply(True))) == Reply(True)
    assert decode_reply(encode_reply(Reply(False, "busy"))) == Reply(False, "busy")
    assert json.loads(encode_reply(Reply(True))) == {"v": 1, "ok": True}


def _raw(obj: object) -> bytes:
    return json.dumps(obj).encode() + b"\n"


@pytest.mark.parametrize(
    "obj",
    [
        [],
        "text",
        {"cwd": _abs("x")},  # no version
        {"v": "1", "cwd": _abs("x")},
        {"v": True, "cwd": _abs("x")},
        {"v": 1},
        {"v": 1, "cwd": "relative"},
        {"v": 1, "cwd": _abs("x"), "args": "a"},
        {"v": 1, "cwd": _abs("x"), "args": ["relative.py"]},
        {"v": 1, "cwd": _abs("x"), "args": [""]},
        {"v": 1, "cwd": _abs("x"), "args": [_abs("a\0b")]},
        {"v": 1, "cwd": _abs("x"), "args": [1]},
        {"v": 1, "cwd": _abs("x"), "flags": []},
    ],
)
def test_bad_requests_are_refused(obj: object) -> None:
    with pytest.raises(ProtocolError):
        decode_request(_raw(obj))


def test_garbage_and_deep_nesting_are_protocol_errors() -> None:
    for data in (b"\xff\xfe\n", b"{not json\n", b"[" * 100_000 + b"\n"):
        with pytest.raises(ProtocolError):
            decode_request(data)


def test_newer_version_is_refused_with_a_reason() -> None:
    with pytest.raises(ProtocolError, match="unsupported version"):
        decode_request(_raw({"v": PROTOCOL_VERSION + 1, "cwd": _abs("x")}))


def test_unknown_flags_and_fields_are_accepted() -> None:
    req = decode_request(_raw({"v": 1, "cwd": _abs("x"), "flags": {"later": 1}, "extra": 2}))
    assert req.flags == {"later": 1} and req.args == []


def test_size_limit() -> None:
    many = [_abs("d", "f" * 200 + str(i)) for i in range(MAX_MESSAGE_BYTES // 200)]
    with pytest.raises(ProtocolError, match="too large"):
        encode_request(Request(_abs("x"), many))
    with pytest.raises(ProtocolError, match="too large"):
        decode_request(b" " * (MAX_MESSAGE_BYTES + 1))


def test_absolute_args(tmp_path: Path) -> None:
    got = absolute_args([".", "a.py", "sub/../b.md", str(tmp_path / "c")], tmp_path)
    assert got == [
        str(tmp_path),
        str(tmp_path / "a.py"),
        str(tmp_path / "b.md"),
        str(tmp_path / "c"),
    ]


def test_instance_id_depends_on_the_data_folder(tmp_path: Path) -> None:
    a, b = instance_id(tmp_path / "a"), instance_id(tmp_path / "b")
    assert a != b
    assert len(a) == 16 and a.isalnum()
    assert instance_id(tmp_path / "a" / ".." / "a") == a
    if IS_WINDOWS:
        assert instance_id(str(tmp_path / "a").upper()) == a
