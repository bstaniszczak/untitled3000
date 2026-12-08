"""The local history diff source without a window: a stored version ↔ the buffer text."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from untitled3000.core.diffdoc import from_texts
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
        assert loaded.caps["restore"]  # hunks / lines restore through apply_rows
        with pytest.raises(ValueError, match="nothing to stage"):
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


def test_apply_rows_builds_the_buffer_edit(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        sid = await history.snapshot(f, b"a\r\nb\r\nc\r\n", "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry, "a\r\nB\r\nc\r\nd\r\n")
        loaded = await src.load(encoding=None, fallback="system")
        doc = build(loaded, ignore_whitespace=False, max_lines=1000, word_diff=False).doc
        rows = [i for i, r in enumerate(doc.rows) if r.kind in "+-"]
        edit = await src.apply_rows("restore", doc, loaded, rows)
        assert edit.path == f
        assert edit.text == "a\r\nb\r\nc\r\n"  # CRLF kept, the added "d" gone
        assert edit.base == "a\r\nB\r\nc\r\nd\r\n"
        assert "Restored 3 lines" in edit.message
        with pytest.raises(ValueError, match="Cannot accept"):
            await src.apply_rows("accept", doc, loaded, rows)
        other = from_texts("a\nq\n", "x\n")  # a document of other texts
        with pytest.raises(ValueError, match="diff changed"):
            await src.apply_rows("restore", other, loaded, [1])

    asyncio.run(go())


def test_a_missing_file_has_the_empty_base(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        sid = await history.snapshot(f, b"keep\n", "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry)  # not open, not on disk
        loaded = await src.load(encoding=None, fallback="system")
        assert loaded.new_text is None
        doc = build(loaded, ignore_whitespace=False, max_lines=1000, word_diff=False).doc
        edit = await src.apply_rows("restore", doc, loaded, [0])
        assert edit.base == "" and edit.text == "keep\n"

    asyncio.run(go())


def test_patch_text_numbers_its_hunks_like_the_document(tmp_path: Path) -> None:
    history, f = make(tmp_path)

    async def go() -> None:
        old = "".join(f"l{i}\n" for i in range(30))
        sid = await history.snapshot(f, old.encode(), "save")
        assert sid is not None
        entry = await history.entry(sid)
        assert entry is not None
        src = HistoryVersion(history, f, entry, old.replace("l2\n", "X\n").replace("l20\n", "Y\n"))
        text = await src.patch_text()
        assert text.startswith("--- main.py (history ")
        assert text.count("\n@@ ") == 2
        assert "-l20\n+Y\n" in text

    asyncio.run(go())
