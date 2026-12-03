"""The local history diff source without a window: a stored version ↔ the buffer text."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from untitled3000.services.local_history import LocalHistory
from untitled3000.ui.diffview.controller import build
from untitled3000.ui.diffview.history import HistoryVersion


def make(tmp_path: Path) -> tuple[LocalHistory, Path]:
    proj = tmp_path / "proj"
    proj.mkdir()
    return LocalHistory(tmp_path / "history", roots=lambda: [proj]), proj / "main.py"


def test_load_diffs_the_version_against_the_buffer(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        sid = await history.snapshot(
            f, b"a\r\nb\r\n", "save", encoding_info={"encoding": "utf-8", "eol": "\r\n"}
        )
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry, "a\nB\nc\n")
        assert src.kind == "history" and src.live
        assert src.suffix().startswith("history ")
        assert src.key[0] == "history"
        loaded = await src.load(encoding=None, fallback="system")
        assert loaded.computed and loaded.fd is None
        assert loaded.new_text == "a\nB\nc\n"
        assert loaded.old_text == "a\nb\n"  # the version's line endings follow the buffer's
        assert not loaded.caps["discard"] and not loaded.caps["stage"]
        built = build(loaded, ignore_whitespace=False, max_lines=1000, word_diff=False)
        assert any(r.kind in ("+", "-") for r in built.doc.rows)
        assert "-b" in await src.patch_text()
        with pytest.raises(ValueError, match="as a whole"):
            await src.apply("discard", {0: None}, None)

    asyncio.run(go())


def test_without_a_buffer_the_disk_is_the_right_side(tmp_path: Path) -> None:
    history, f = make(tmp_path)
    f.write_bytes(b"on disk\n")

    async def go() -> None:
        sid = await history.snapshot(f, b"old\n", "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry)
        loaded = await src.load(encoding=None, fallback="system")
        assert (loaded.old_text, loaded.new_text) == ("old\n", "on disk\n")
        f.unlink()
        gone = await src.load(encoding=None, fallback="system")
        assert gone.new_text is None  # a deleted file: only the old side

    asyncio.run(go())


def test_sync_buffer_takes_the_providers_text(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        sid = await history.snapshot(f, b"x\n", "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry, "stale\n")
        src.sync_buffer()  # no provider: unchanged
        assert src.buffer_text == "stale\n"
        src.buffer_provider = lambda: "fresh\n"
        src.sync_buffer()
        assert src.buffer_text == "fresh\n"

    asyncio.run(go())


def test_a_missing_blob_is_an_error_not_a_crash(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        sid = await history.snapshot(f, b"x\n", "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        for blob in (tmp_path / "history").rglob("*"):
            if blob.is_file() and len(blob.name) == 64:
                blob.unlink()
        src = HistoryVersion(history, f, entry, "now\n")
        with pytest.raises(RuntimeError, match="not available"):
            await src.load(encoding=None, fallback="system")

    asyncio.run(go())
