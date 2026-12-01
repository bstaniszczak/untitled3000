from __future__ import annotations

import codecs
import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from untitled3000.core import safe_write, textfile
from untitled3000.core.textfile import (
    BinaryFileError,
    TextFormat,
    decode_bytes,
    decode_with,
    detect_eol,
    read_text_file,
    read_text_file_as,
    write_text_file,
)


def test_decode_utf8_and_boms() -> None:
    assert decode_bytes("zażółć".encode()) == ("zażółć", "utf-8", False)
    assert decode_bytes(codecs.BOM_UTF8 + b"x") == ("x", "utf-8", True)
    assert decode_bytes(codecs.BOM_UTF16_LE + "ą".encode("utf-16-le")) == ("ą", "utf-16-le", True)
    assert decode_bytes(codecs.BOM_UTF16_BE + "ą".encode("utf-16-be")) == ("ą", "utf-16-be", True)


def test_decode_fallback_encoding() -> None:
    text, enc, bom = decode_bytes("zażółć".encode("cp1250"), "cp1250")
    assert (text, enc, bom) == ("zażółć", "cp1250", False)


@pytest.mark.parametrize(
    ("text", "eol", "mixed"),
    [
        ("a\nb\n", "\n", False),
        ("a\r\nb\r\n", "\r\n", False),
        ("a\rb\r", "\r", False),
        ("a\r\nb\nc\r\n", "\r\n", True),
        ("no breaks", "\n", False),
    ],
)
def test_detect_eol(text: str, eol: str, mixed: bool) -> None:
    assert detect_eol(text) == (eol, mixed)


def test_detect_eol_default_when_empty() -> None:
    assert detect_eol("", "\r\n") == ("\r\n", False)


def test_roundtrip_preserves_bytes(tmp_path: Path) -> None:
    for data in [
        "a\r\nżółw\r\n".encode(),
        codecs.BOM_UTF8 + b"x\ny",
        codecs.BOM_UTF16_LE + "ą\r\nb".encode("utf-16-le"),
        "zażółć\n".encode("cp1250"),
    ]:
        p = tmp_path / "f.txt"
        p.write_bytes(data)
        loaded = read_text_file(p, fallback_encoding="cp1250")
        write_text_file(p, loaded.text, loaded.fmt)
        assert p.read_bytes() == data


def test_binary_detection(tmp_path: Path) -> None:
    p = tmp_path / "b.bin"
    p.write_bytes(b"abc\x00def")
    with pytest.raises(BinaryFileError):
        read_text_file(p)
    assert read_text_file(p, allow_binary=True).text.startswith("abc")


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    p = tmp_path / "x.py"
    p.write_text("old", encoding="utf-8")
    st = write_text_file(p, "new", TextFormat())
    assert p.read_text(encoding="utf-8") == "new"
    assert st.st_size == 3
    assert [f.name for f in tmp_path.iterdir()] == ["x.py"]


def test_non_atomic_write(tmp_path: Path) -> None:
    p = tmp_path / "y.txt"
    write_text_file(p, "hello", TextFormat(), atomic=False)
    assert p.read_text(encoding="utf-8") == "hello"


def test_unencodable_text_raises(tmp_path: Path) -> None:
    with pytest.raises(UnicodeEncodeError):
        write_text_file(tmp_path / "z.txt", "emoji 😀", TextFormat(encoding="cp1250"))


def test_decode_with_forced_encoding(tmp_path: Path) -> None:
    assert decode_with("zażółć".encode("cp1250"), "cp1250") == ("zażółć", False)
    assert decode_with(codecs.BOM_UTF16_LE + "ą".encode("utf-16-le"), "utf-16-le") == ("ą", True)
    text, _ = decode_with("ż".encode(), "cp1250")  # wrong guess: no crash, mojibake
    assert text and "ż" not in text
    p = tmp_path / "x.txt"
    p.write_bytes("a\r\nż\r\n".encode("iso8859-2"))
    loaded = read_text_file_as(p, "iso8859-2")
    assert loaded.text == "a\r\nż\r\n"
    assert loaded.fmt.encoding == "iso8859-2"
    assert loaded.fmt.eol == "\r\n"


def test_format_labels() -> None:
    assert TextFormat("utf-8", True, "\r\n").encoding_label == "UTF-8 with BOM"
    assert TextFormat("utf-8", True, "\r\n").eol_name == "CRLF"


# -- a failed save never truncates the file (D-2) ------------------------------------------------
def _fail_after(n: int, err: int) -> Callable[[int, bytes], None]:
    """A fake ``safe_write._write_fd``: writes ``n`` bytes, then fails with ``err``."""

    def write(fd: int, data: bytes) -> None:
        os.write(fd, data[:n])
        raise OSError(err, os.strerror(err))

    return write


@pytest.mark.parametrize("err", [errno.ENOSPC, errno.EIO, errno.EDQUOT])
def test_failed_data_write_keeps_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, err: int
) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"precious original")
    monkeypatch.setattr(safe_write, "_write_fd", _fail_after(4, err))
    with pytest.raises(OSError) as info:
        write_text_file(p, "new text that does not fit", TextFormat())
    assert info.value.errno == err
    assert p.read_bytes() == b"precious original"
    assert [f.name for f in tmp_path.iterdir()] == ["x.txt"]


def test_failed_fsync_keeps_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"precious original")

    def fsync(_fd: int) -> None:
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(safe_write.os, "fsync", fsync)
    with pytest.raises(OSError):
        write_text_file(p, "new", TextFormat())
    monkeypatch.undo()
    assert p.read_bytes() == b"precious original"
    assert [f.name for f in tmp_path.iterdir()] == ["x.txt"]


def test_no_folder_write_permission_falls_back_to_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"old")

    def denied(_directory: Path, _name: str, **_kw: object) -> tuple[int, Path]:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(safe_write, "create_temp", denied)
    st = write_text_file(p, "new", TextFormat())
    assert p.read_bytes() == b"new"
    assert st.st_size == 3


def test_locked_target_falls_back_to_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows: the target is open in another program without delete sharing."""
    p = tmp_path / "x.txt"
    p.write_bytes(b"old")

    def locked(_src: object, _dst: object) -> None:
        e = PermissionError(errno.EACCES, "used by another process")
        setattr(e, "winerror", 32)  # noqa: B010 - not an attribute outside Windows
        raise e

    monkeypatch.setattr(safe_write.os, "replace", locked)
    write_text_file(p, "new", TextFormat())
    monkeypatch.undo()
    assert p.read_bytes() == b"new"
    assert [f.name for f in tmp_path.iterdir()] == ["x.txt"]


def test_failed_replace_with_io_error_does_not_write_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"old")
    in_place: list[Path] = []

    def replace(_src: object, _dst: object) -> None:
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(safe_write.os, "replace", replace)
    monkeypatch.setattr(textfile, "write_in_place", lambda path, _data: in_place.append(path))
    with pytest.raises(OSError):
        write_text_file(p, "new", TextFormat())
    assert in_place == []
    monkeypatch.undo()
    assert p.read_bytes() == b"old"
