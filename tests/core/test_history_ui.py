from __future__ import annotations

import codecs
import datetime as dt

from untitled3000.core import history_ui as h
from untitled3000.core.textfile import TextFormat

NOW = int(dt.datetime(2026, 12, 3, 12, 0, 0).timestamp() * 1000)


def test_encoding_info_of() -> None:
    fmt = TextFormat(encoding="utf-16-le", bom=True, eol="\r\n")
    assert h.encoding_info_of(fmt) == {"encoding": "utf-16-le", "bom": True, "eol": "\r\n"}


def test_decode_version_uses_the_encoding_info() -> None:
    data = "zażółć\n".encode("cp1250")
    assert h.decode_version(data, {"encoding": "cp1250"}) == "zażółć\n"
    u16 = codecs.BOM_UTF16_LE + "ab\n".encode("utf-16-le")
    assert h.decode_version(u16, {"encoding": "utf-16-le", "bom": True}) == "ab\n"


def test_decode_version_defaults_and_bad_input() -> None:
    assert h.decode_version(codecs.BOM_UTF8 + b"x", None) == "x"
    assert h.decode_version(b"a\xffb", {"encoding": "utf-8"}) == "a�b"
    assert h.decode_version(b"abc", {"encoding": "no-such-codec"}) == "abc"


def test_text_for_buffer_keeps_the_buffers_line_endings() -> None:
    assert h.text_for_buffer("a\nb\n", "x\r\ny\r\n") == "a\r\nb\r\n"
    assert h.text_for_buffer("a\nb\n", "x\ny\n") == "a\nb\n"


def test_format_age() -> None:
    assert h.format_age(NOW, NOW - 10_000) == "just now"
    assert h.format_age(NOW, NOW - 5 * 60_000) == "5 min ago"
    assert h.format_age(NOW, NOW - 3 * 3600_000) == "3 h ago"
    assert h.format_age(NOW, NOW - 86400_000) == "1 day ago"
    assert h.format_age(NOW, NOW - 3 * 86400_000) == "3 days ago"
    assert h.format_age(NOW, NOW + 5000) == "just now"  # clock skew


def test_format_time_and_title_suffix() -> None:
    t = int(dt.datetime(2026, 12, 3, 12, 41, 7).timestamp() * 1000)
    assert h.format_time(t, NOW) == "12:41:07"
    assert h.format_time(t - 86400_000, NOW) == "2026-12-02 12:41"
    assert h.history_title_suffix(t) == "history 12:41"


def test_format_size_and_reason() -> None:
    assert h.format_size(12) == "12 B"
    assert h.format_size(2048) == "2.0 KB"
    assert h.format_size(3 * 1024 * 1024) == "3.0 MB"
    assert h.reason_label("save") == "Save"
    assert h.reason_label("custom") == "custom"


def test_version_row() -> None:
    row = h.version_row(
        time_ms=NOW - 120_000, now_ms=NOW, reason="reload", size=1500, lines=10, buffer_lines=7
    )
    assert row.text == "11:58:00  (2 min ago)"
    assert row.hint == "Reload (changed on disk)"
    assert row.detail == "1.5 KB · 10 lines (+3 vs the buffer)"
    same = h.version_row(time_ms=NOW, now_ms=NOW, reason="save", size=3, lines=1, buffer_lines=1)
    assert same.detail == "3 B · 1 line"
    unknown = h.version_row(
        time_ms=NOW, now_ms=NOW, reason="save", size=3, lines=None, buffer_lines=1
    )
    assert unknown.detail == "3 B"


def test_deleted_row() -> None:
    row = h.deleted_row(
        rel_path="src/old.py", time_ms=NOW - 86400_000 * 2, now_ms=NOW, size=10, lines=2
    )
    assert row.text == "src/old.py"
    assert row.hint == "last seen 2 days ago"
    assert row.detail.endswith("10 B · 2 lines")


def test_times_that_cannot_be_shown_never_raise() -> None:
    """Review A1-5: a foreign row's time_ms must not break opening the list."""
    for t in (2**62, -(2**40), -1):
        h.format_time(t, NOW)
        h.format_time(NOW, t)
        h.short_time(t)
        h.version_row(time_ms=t, now_ms=NOW, reason="save", size=1, lines=1, buffer_lines=1)
        h.deleted_row(rel_path="a", time_ms=t, now_ms=NOW, size=1, lines=None)
    assert h.format_time(2**62, NOW) == "?" and h.short_time(2**62) == "?"


def test_buffer_copy_limit() -> None:
    """Review C-3: the size check happens before a buffer is copied on the GUI thread."""
    assert h.buffer_copy_limit(1000, "utf-8") == 1000
    assert h.buffer_copy_limit(1000, "UTF_8") == 1000
    assert h.buffer_copy_limit(1000, "cp1250") == 3000  # "€" is 3 bytes in UTF-8, 1 here
    assert h.buffer_copy_limit(1000, "utf-16-le") == 3000
    assert h.buffer_copy_limit(0, "utf-8") == 0
