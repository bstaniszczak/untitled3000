"""Undo of the last multi-file edit (core/multi_edit_undo.py): when it may go ahead."""

from __future__ import annotations

from pathlib import Path

from untitled3000.core import multi_edit_undo as U
from untitled3000.core.textfile import content_hash

TAB = Path("a.py")
DISK = Path("b.py")
WRITTEN = b"after\n"


def record() -> U.MultiEditRecord:
    return U.MultiEditRecord(
        "Rename foo",
        (U.tab_file("a", TAB, 7, 3), U.disk_file("b", DISK, b"before\n", WRITTEN)),
    )


def untouched() -> dict[str, U.FileState]:
    return {
        "a": U.FileState(tab=(7, 3)),
        "b": U.FileState(disk_hash=content_hash(WRITTEN)),
    }


def test_record_keeps_what_undo_needs() -> None:
    tab, disk = record().files
    assert (tab.kind, tab.buffer_id, tab.counter) == ("tab", 7, 3)
    assert (disk.kind, disk.before, disk.after_hash) == ("disk", b"before\n", content_hash(WRITTEN))


def test_untouched_files_allow_undo() -> None:
    res = U.check_undo(record(), untouched())
    assert res.ok and res.changed == ()


def test_changed_tab_counter_refuses() -> None:
    now = untouched()
    now["a"] = U.FileState(tab=(7, 4))  # typed in the tab since
    res = U.check_undo(record(), now)
    assert not res.ok and res.changed == (TAB,)


def test_replaced_tab_buffer_or_closed_tab_refuses() -> None:
    now = untouched()
    now["a"] = U.FileState(tab=(8, 3))  # same counter, another buffer
    assert U.check_undo(record(), now).changed == (TAB,)
    now["a"] = U.FileState(tab=None)  # the tab was closed
    assert U.check_undo(record(), now).changed == (TAB,)


def test_changed_disk_file_refuses() -> None:
    now = untouched()
    now["b"] = U.FileState(disk_hash=content_hash(b"edited elsewhere\n"))
    assert U.check_undo(record(), now).changed == (DISK,)
    now["b"] = U.FileState(disk_hash=None)  # deleted / unreadable
    assert U.check_undo(record(), now).changed == (DISK,)


def test_disk_file_opened_meanwhile_is_compared_by_its_tab() -> None:
    now = untouched()
    # the tab holds exactly what was written: fine (the disk is not consulted)
    now["b"] = U.FileState(tab=(9, 1), tab_hash=content_hash(WRITTEN), disk_hash=None)
    assert U.check_undo(record(), now).ok
    # the user typed in it: refused, even though the disk still matches
    now["b"] = U.FileState(
        tab=(9, 2), tab_hash=content_hash(b"typed\n"), disk_hash=content_hash(WRITTEN)
    )
    assert U.check_undo(record(), now).changed == (DISK,)
    now["b"] = U.FileState(tab=(9, 2))  # no hash supplied: cannot prove it, refuse
    assert U.check_undo(record(), now).changed == (DISK,)


def test_all_changed_files_are_listed_in_order_and_missing_state_counts() -> None:
    res = U.check_undo(record(), {})
    assert res.changed == (TAB, DISK)
    now = untouched()
    now["a"] = U.FileState(tab=(7, 99))
    now["b"] = U.FileState(disk_hash=b"x")
    assert U.check_undo(record(), now).changed == (TAB, DISK)


def test_empty_record_is_ok() -> None:
    assert U.check_undo(U.MultiEditRecord("x", ()), {}).ok


def test_disk_file_with_a_tab_that_differs_from_the_disk() -> None:
    # step C must update that tab as well when it undoes: the check only says whether it may
    now = untouched()
    now["b"] = U.FileState(
        tab=(9, 1), tab_hash=content_hash(WRITTEN), disk_hash=content_hash(b"stale disk\n")
    )
    assert U.check_undo(record(), now).ok  # the tab holds the edit; the disk is not consulted
    now["b"] = U.FileState(
        tab=(9, 1), tab_hash=content_hash(b"other\n"), disk_hash=content_hash(WRITTEN)
    )
    assert U.check_undo(record(), now).changed == (DISK,)
