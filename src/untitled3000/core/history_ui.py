"""Pure logic of the local history UI (wx-free, no I/O): when to keep the previous disk
content, how a version is decoded, and how the quick panel rows read.

The store (``services/local_history``) keeps bytes; everything that turns them into text a
user sees or puts into a buffer is here, so it can be tested without a window.
"""

from __future__ import annotations

import codecs
import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from untitled3000.core.minimal_edit import match_line_endings
from untitled3000.core.textfile import TextFormat

#: ``Entry.reason`` values the editor writes (the store keeps any string)
SAVE = "save"
RELOAD = "reload"
REVERT = "revert"

REASON_LABELS = {
    SAVE: "Save",
    RELOAD: "Reload (changed on disk)",
    REVERT: "Before discard",
    "agent": "Agent",
    "manual": "Manual",
}

#: the most versions the quick panel lists (the newest ones)
MAX_PANEL_ROWS = 500


def encoding_info_of(fmt: TextFormat) -> dict[str, Any]:
    """What the store keeps with a snapshot so the text can be shown / restored correctly."""
    return {"encoding": fmt.encoding, "bom": fmt.bom, "eol": fmt.eol}


def buffer_copy_limit(max_file_bytes: int, encoding: str) -> int:
    """The biggest buffer (Scintilla's UTF-8 length, ``GetLength()``) worth copying for a
    version: its encoded bytes may not exceed ``max_file_bytes`` (the store skips bigger
    ones). UTF-8 is exact; any other encoding needs at least a third of the UTF-8 bytes
    (a 3- or 4-byte UTF-8 character takes 1-4 bytes elsewhere), hence three times the limit."""
    if max_file_bytes <= 0:
        return 0
    return max_file_bytes if encoding.lower().replace("_", "-") == "utf-8" else 3 * max_file_bytes


def decode_version(data: bytes, info: Mapping[str, Any] | None) -> str:
    """The text of a stored version: decoded with its ``encoding_info`` (default UTF-8), a
    BOM dropped (the editor keeps it as a flag, not in the text), bad bytes replaced."""
    enc = "utf-8"
    if info:
        enc = str(info.get("encoding") or "utf-8")
    try:
        codecs.lookup(enc)
    except LookupError:
        enc = "utf-8"
    if enc == "utf-8" and data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8) :]
    text = data.decode(enc, "replace")
    return text[1:] if text.startswith("\ufeff") else text


def text_for_buffer(version_text: str, buffer_text: str) -> str:
    """``version_text`` with the line endings of the buffer it replaces text in (when the
    buffer uses one kind), so a restore does not change every line ending."""
    return match_line_endings(buffer_text, version_text)


def format_age(now_ms: int, then_ms: int) -> str:
    """``just now``, ``5 min ago``, ``3 h ago``, ``2 days ago``."""
    secs = max(0, (now_ms - then_ms) // 1000)
    if secs < 45:
        return "just now"
    if secs < 3600:
        return f"{max(1, round(secs / 60))} min ago"
    if secs < 86400:
        return f"{round(secs / 3600)} h ago"
    days = round(secs / 86400)
    return f"{days} day{'s' if days != 1 else ''} ago"


def _local(time_ms: int) -> dt.datetime | None:
    """The local time of ``time_ms``; None when the platform cannot represent it (a
    negative or far-future time raises on Windows)."""
    try:
        return dt.datetime.fromtimestamp(time_ms / 1000)
    except OverflowError, OSError, ValueError, TypeError:
        return None


def format_time(time_ms: int, now_ms: int | None = None) -> str:
    """The local clock time of a version; with the date when it is not from today; ``?``
    for a time that cannot be shown. Never raises."""
    when = _local(time_ms)
    if when is None:
        return "?"
    now = _local(now_ms) if now_ms is not None else None
    if now is not None and when.date() == now.date():
        return when.strftime("%H:%M:%S")
    return when.strftime("%Y-%m-%d %H:%M")


def short_time(time_ms: int) -> str:
    """``12:41`` (the tab title of a history diff); ``?`` for a time that cannot be shown."""
    when = _local(time_ms)
    return when.strftime("%H:%M") if when is not None else "?"


def format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def reason_label(reason: str) -> str:
    return REASON_LABELS.get(reason, reason or "?")


@dataclass(frozen=True, slots=True)
class PanelRow:
    """One row of a history quick panel (turned into a ``QuickItem`` by the UI)."""

    text: str
    hint: str
    detail: str


def version_row(
    *,
    time_ms: int,
    now_ms: int,
    reason: str,
    size: int,
    lines: int | None,
    buffer_lines: int | None,
) -> PanelRow:
    """``12:41:07  (5 min ago)`` | the reason | ``1.2 KB · 120 lines (+3 vs the buffer)``.

    The line difference is the stored line count against the buffer's — cheap (no blob is
    read); a ``+a -b`` count would need every version's text."""
    parts = [format_size(size)]
    if lines is not None:
        item = f"{lines} line{'s' if lines != 1 else ''}"
        if buffer_lines is not None and buffer_lines != lines:
            item += f" ({lines - buffer_lines:+d} vs the buffer)"
        parts.append(item)
    return PanelRow(
        f"{format_time(time_ms, now_ms)}  ({format_age(now_ms, time_ms)})",
        reason_label(reason),
        " · ".join(parts),
    )


def deleted_row(
    *, rel_path: str, time_ms: int, now_ms: int, size: int, lines: int | None
) -> PanelRow:
    """``src/old.py`` | last seen ``2 days ago`` | ``2026-12-01 10:15 · 1.2 KB``."""
    return PanelRow(
        rel_path,
        f"last seen {format_age(now_ms, time_ms)}",
        f"{format_time(time_ms)} · {format_size(size)}"
        + (f" · {lines} lines" if lines is not None else ""),
    )


def history_title_suffix(time_ms: int) -> str:
    """``history 12:41`` — the tab title is ``DIFF: main.py (history 12:41)``."""
    return f"history {short_time(time_ms)}"
