from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.history_policy import HistoryLimits
from untitled3000.core.textfile import TextFormat
from untitled3000.services.local_history import LocalHistory
from untitled3000.services.local_history.recorder import HistoryRecorder


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime().start()
    yield rt
    rt.shutdown()


def make(tmp_path: Path, runtime: AsyncRuntime, *, enabled: bool = True) -> HistoryRecorder:
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    history = LocalHistory(
        tmp_path / "history",
        roots=lambda: [proj],
        limits=lambda: HistoryLimits(enabled=enabled),
    )
    return HistoryRecorder(history, runtime.submit)


def versions(rec: HistoryRecorder, path: Path) -> list[tuple[str, bytes]]:
    store = rec.history.store_for(path)
    out: list[tuple[str, bytes]] = []
    for e in store.timeline(path):
        rid = store.row_id(e.id)
        out.append((e.reason, (store.read(rid) if rid is not None else None) or b""))
    return out


def wait_for(cond: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_record_is_fire_and_forget(tmp_path: Path, runtime: AsyncRuntime) -> None:
    rec = make(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    rec.record(f, b"one\n", "manual")
    wait_for(lambda: len(versions(rec, f)) == 1)
    assert versions(rec, f) == [("manual", b"one\n")]


def test_save_keeps_the_previous_disk_content_once(tmp_path: Path, runtime: AsyncRuntime) -> None:
    rec = make(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"old\n")
    prior = rec.prior_disk(f)
    assert prior == b"old\n"
    f.write_bytes(b"new\n")
    rec.record_saved(f, b"new\n", TextFormat(), prior)
    wait_for(lambda: len(versions(rec, f)) == 2)
    assert versions(rec, f) == [("save", b"new\n"), ("save", b"old\n")]
    # the file has history now: the next save keeps only its own bytes
    assert rec.prior_disk(f) is None


def test_save_of_text_encodes_with_the_format(tmp_path: Path, runtime: AsyncRuntime) -> None:
    rec = make(tmp_path, runtime)
    f = tmp_path / "proj" / "a.txt"
    rec.record_saved(f, "zażółć\n", TextFormat(encoding="cp1250"))
    wait_for(lambda: len(versions(rec, f)) == 1)
    assert versions(rec, f)[0][1] == "zażółć\n".encode("cp1250")
    entry = rec.history.store_for(f).timeline(f)[0]
    assert entry.encoding_info is not None
    assert entry.encoding_info["encoding"] == "cp1250"


def test_prior_disk_skips_missing_empty_and_big_files(
    tmp_path: Path, runtime: AsyncRuntime
) -> None:
    rec = make(tmp_path, runtime)
    p = tmp_path / "proj"
    assert rec.prior_disk(p / "missing.py") is None
    (p / "empty.py").write_bytes(b"")
    assert rec.prior_disk(p / "empty.py") is None
    (p / "big.py").write_bytes(b"x" * (2048 * 1024 + 1))
    assert rec.prior_disk(p / "big.py") is None


def test_disabled_records_nothing(tmp_path: Path, runtime: AsyncRuntime) -> None:
    rec = make(tmp_path, runtime, enabled=False)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"old\n")
    assert rec.prior_disk(f) is None
    rec.record(f, b"x\n", "save")
    rec.record_saved(f, b"x\n", TextFormat())
    rec.record_reload(f, "y\n", TextFormat())
    rec.record_disk(f, "revert")
    time.sleep(0.3)
    assert versions(rec, f) == []


def test_reload_keeps_the_buffer_then_the_new_disk_content(
    tmp_path: Path, runtime: AsyncRuntime
) -> None:
    rec = make(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"from git\n")
    rec.record_reload(f, "my edits\n", TextFormat())
    wait_for(lambda: len(versions(rec, f)) == 2)
    assert versions(rec, f) == [("reload", b"from git\n"), ("reload", b"my edits\n")]
    # a clean buffer: only the disk content
    f.write_bytes(b"again\n")
    rec.record_reload(f, None, TextFormat())
    wait_for(lambda: len(versions(rec, f)) == 3)
    assert versions(rec, f)[0] == ("reload", b"again\n")


def test_snapshot_before_revert(tmp_path: Path, runtime: AsyncRuntime) -> None:
    rec = make(tmp_path, runtime)
    f = tmp_path / "proj" / "a.py"
    f.write_bytes(b"work\n")
    runtime.submit(rec.snapshot_before_revert(f)).result(timeout=5)
    assert versions(rec, f) == [("revert", b"work\n")]
    # a vanished file is skipped quietly
    runtime.submit(rec.snapshot_before_revert(tmp_path / "proj" / "gone.py")).result(timeout=5)


def test_a_stopped_runtime_never_raises(tmp_path: Path) -> None:
    rt = AsyncRuntime().start()
    rec = make(tmp_path, rt)
    rt.shutdown()
    rec.record(tmp_path / "proj" / "a.py", b"x", "save")  # must not raise
