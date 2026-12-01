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
    decode_detect,
    decode_with,
    detect_eol,
    encode_text,
    encoding_title,
    read_text_file,
    read_text_file_as,
    suggest_encodings,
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


class _CountingFile:
    """A binary file that counts the bytes read from it."""

    def __init__(self, path: Path, counter: list[int]) -> None:
        self._f = open(path, "rb")  # noqa: SIM115 - closed in __exit__
        self._counter = counter

    def __enter__(self) -> _CountingFile:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._f.close()

    def fileno(self) -> int:
        return self._f.fileno()

    def seek(self, pos: int) -> int:
        return self._f.seek(pos)

    def read(self, n: int = -1) -> bytes:
        data = self._f.read(n)
        self._counter[0] += len(data)
        return data


def test_binary_and_too_large_files_are_refused_before_reading_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review W-13: a Goto Anything preview read whole (multi-GB) files before checking."""
    read = [0]
    monkeypatch.setattr(textfile, "open", lambda p, _m: _CountingFile(p, read), raising=False)
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00" + b"z" * 1_000_000)
    with pytest.raises(BinaryFileError):
        read_text_file(binary)
    assert read[0] <= 8192
    read[0] = 0
    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * 1_000_000)
    with pytest.raises(textfile.FileTooLargeError) as err:
        read_text_file(big, max_size=999_999)
    assert err.value.size == 1_000_000 and read[0] == 0
    assert len(read_text_file(big, max_size=1_000_000).text) == 1_000_000
    assert read[0] == 1_000_000 + 8192  # the probe, then the whole file once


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


# -- lossy decoding is flagged, with encodings that would read the file (D-3) -------------------
CP1250 = "zażółć = café\n".encode("cp1250")


def test_utf8_fallback_on_cp1250_bytes_is_lossy_and_suggests_cp1250(tmp_path: Path) -> None:
    """Linux / macOS: "system" is UTF-8, so a cp1250 file fell back to UTF-8 with U+FFFD."""
    p = tmp_path / "pl.txt"
    p.write_bytes(CP1250)
    loaded = read_text_file(p, fallback_encoding="utf-8")
    assert loaded.lossy and "�" in loaded.text
    assert loaded.fmt.encoding == "utf-8"
    assert loaded.suggested[0] == "cp1250"
    assert "utf-8" not in loaded.suggested
    assert encode_text(loaded.text, loaded.fmt) != CP1250  # saving would lose the bytes


def test_clean_decodes_are_not_lossy(tmp_path: Path) -> None:
    p = tmp_path / "pl.txt"
    p.write_bytes(CP1250)
    loaded = read_text_file(p, fallback_encoding="cp1250")
    assert (loaded.lossy, loaded.suggested) == (False, ())
    p.write_bytes("a real � in UTF-8\n".encode())
    assert not read_text_file(p).lossy
    assert not read_text_file_as(p, "utf-8").lossy


def test_reopen_with_a_wrong_encoding_is_lossy(tmp_path: Path) -> None:
    p = tmp_path / "pl.txt"
    p.write_bytes(CP1250)
    loaded = read_text_file_as(p, "utf-8")
    assert loaded.lossy and loaded.suggested[0] == "cp1250"
    good = read_text_file_as(p, "cp1250")
    assert not good.lossy and good.text == "zażółć = café\n"


def test_suggestions_skip_the_failed_encoding_and_utf16() -> None:
    data = b"\x81\x8d abc"  # undefined in cp1250 and cp1252
    got = suggest_encodings(data, prefer=("cp1250",), exclude="utf-8")
    assert "cp1250" not in got and "cp1252" not in got and "utf-8" not in got
    assert not any(e.startswith("utf-16") for e in got)
    assert got[-1] == "iso8859-1"  # latin-1 reads anything: offered last, never first
    assert decode_detect(data, "cp1250").lossy


def test_encoding_titles() -> None:
    assert encoding_title("cp1250") == "Windows-1250 (Central European)"
    assert encoding_title("latin-1") == "ISO-8859-1 (Latin-1)"
    assert encoding_title("utf-16-le") == "UTF-16 LE"


# -- defer_text: UTF-8 stays bytes for SetTextRaw (review W-31) ---------------------------------
@pytest.mark.parametrize(
    "data",
    [
        b"plain\nascii\n",
        "zażółć gęślą\r\njaźń\r\n".encode(),
        codecs.BOM_UTF8 + b"bom\nline\r\n",
        b"",
        b"no eol",
        b"mixed\r\nand\nlf\rcr",
    ],
)
def test_defer_text_matches_the_decoded_read(tmp_path: Path, data: bytes) -> None:
    p = tmp_path / "f.txt"
    p.write_bytes(data)
    full = textfile.read_text_file(p)
    lazy = textfile.read_text_file(p, defer_text=True)
    assert lazy.raw is not None and lazy.text == ""
    assert lazy.raw.decode() == full.text
    assert (lazy.fmt, lazy.mixed_eol, lazy.lossy, lazy.size) == (
        full.fmt,
        full.mixed_eol,
        full.lossy,
        full.size,
    )


@pytest.mark.parametrize(
    "data",
    [
        "zażółć".encode("cp1250"),  # not UTF-8: decoded the usual way
        "x".encode("utf-16"),  # BOM of another encoding
        b"ok \xff\xfe broken",  # lossy
        b"before\x00after\n",  # SetTextRaw would stop at the NUL
        codecs.BOM_UTF8 + b"bom\x00\n",
    ],
)
def test_defer_text_falls_back_to_decoding(tmp_path: Path, data: bytes) -> None:
    p = tmp_path / "f.txt"
    p.write_bytes(data)
    full = textfile.read_text_file(p, fallback_encoding="cp1250", allow_binary=True)
    lazy = textfile.read_text_file(
        p, fallback_encoding="cp1250", allow_binary=True, defer_text=True
    )
    assert lazy.raw is None
    assert lazy == full


def test_detect_eol_on_bytes_agrees_with_str() -> None:
    for s in ("a\r\nb\r\n", "a\nb\r\nc\n", "a\rb", "none", "", "\r\n\r\n\n"):
        assert textfile.detect_eol(s.encode(), "\n") == textfile.detect_eol(s, "\n")


def test_with_bom_prefixes_only_for_a_bom_format() -> None:
    assert textfile.with_bom(b"x", textfile.TextFormat("utf-8", True, "\n")) == b"\xef\xbb\xbfx"
    assert textfile.with_bom(b"x", textfile.TextFormat("utf-8", False, "\n")) == b"x"
    fmt = textfile.TextFormat("utf-8", True, "\n")
    assert textfile.with_bom("é".encode(), fmt) == textfile.encode_text("é", fmt)
