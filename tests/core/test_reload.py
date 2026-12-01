from __future__ import annotations

import random
from pathlib import Path

import pytest

from untitled3000.core.reload import (
    LineMap,
    ReloadAction,
    content_hash,
    decide,
    file_hash,
    map_line,
    mtime_ambiguous,
)
from untitled3000.core.watch import Changed, Created, Deleted

P = Path("f.txt")


# --- decide -----------------------------------------------------------------------------------


def test_decide_clean_changed_reloads() -> None:
    assert decide(False, 1, 10, Changed(P, 2, 10)) is ReloadAction.RELOAD
    assert decide(False, 1, 10, Changed(P, 1, 11)) is ReloadAction.RELOAD


def test_decide_dirty_changed_conflicts() -> None:
    assert decide(True, 1, 10, Changed(P, 2, 12)) is ReloadAction.CONFLICT


def test_decide_same_state_is_none() -> None:
    assert decide(False, 5, 10, Changed(P, 5, 10)) is ReloadAction.NONE
    assert decide(True, 5, 10, Changed(P, 5, 10)) is ReloadAction.NONE


def test_decide_deleted() -> None:
    assert decide(False, 5, 10, Deleted(P)) is ReloadAction.DELETED
    assert decide(True, 5, 10, Deleted(P)) is ReloadAction.DELETED


def test_decide_created_after_delete() -> None:
    # buffer kept the text of a deleted file (dirty) → file reappears → conflict
    assert decide(True, None, None, Created(P, 7, 3)) is ReloadAction.CONFLICT
    assert decide(False, None, None, Created(P, 7, 3)) is ReloadAction.RELOAD


def test_decide_hash_tie_breaker() -> None:
    a, b = content_hash(b"aaa"), content_hash(b"bbb")
    # same mtime/size but different content (coarse mtime) → change
    assert decide(False, 5, 3, Changed(P, 5, 3), known_hash=a, disk_hash=b) is ReloadAction.RELOAD
    # touched (new mtime) but identical content → nothing to do
    assert decide(True, 5, 3, Changed(P, 9, 3), known_hash=a, disk_hash=a) is ReloadAction.NONE
    # only one hash → falls back to mtime/size
    assert decide(False, 5, 3, Changed(P, 5, 3), known_hash=a) is ReloadAction.NONE


def test_mtime_ambiguous() -> None:
    s = 1_000_000_000
    assert mtime_ambiguous(100 * s, 101 * s)  # modified 1 s before the snapshot
    assert not mtime_ambiguous(100 * s, 103 * s)
    assert mtime_ambiguous(100 * s, 99 * s)  # mtime in the future (clock skew)
    assert not mtime_ambiguous(100 * s, 100 * s + 10, granularity_ns=1)


def test_file_hash_matches_content_hash(tmp_path: Path) -> None:
    f = tmp_path / "x.bin"
    data = bytes(range(256)) * 5000
    f.write_bytes(data)
    assert file_hash(f, chunk=4096) == content_hash(data)


# --- line mapping -----------------------------------------------------------------------------


def lines(n: int, prefix: str = "line") -> list[str]:
    return [f"{prefix} {i}\n" for i in range(n)]


def test_identical_text_maps_identity() -> None:
    old = lines(10)
    m = LineMap(old, list(old))
    assert [m(i) for i in range(10)] == list(range(10))


def test_insertion_above_caret_shifts_down() -> None:
    old = lines(10)
    new = [*old[:2], "new a\n", "new b\n", "new c\n", *old[2:]]
    assert map_line(old, new, 5) == 8
    assert map_line(old, new, 1) == 1  # above the insertion: unchanged
    assert map_line(old, new, 2) == 5


def test_deletion_above_caret_shifts_up() -> None:
    old = lines(10)
    new = old[:2] + old[5:]
    assert map_line(old, new, 7) == 4
    assert map_line(old, new, 0) == 0


def test_caret_inside_deleted_block_goes_to_following_line() -> None:
    old = lines(10)
    new = old[:3] + old[6:]
    assert new[map_line(old, new, 4)] == "line 6\n"


def test_caret_inside_replaced_block_keeps_offset_clamped() -> None:
    old = lines(10)
    new = [*old[:3], "x\n", "y\n", *old[7:]]  # 4 lines (3..6) replaced by 2
    assert map_line(old, new, 3) == 3
    assert map_line(old, new, 4) == 4
    assert map_line(old, new, 6) == 4  # clamped to the replacement
    assert map_line(old, new, 7) == 5


def test_edit_on_caret_line_keeps_line() -> None:
    old = lines(10)
    new = list(old)
    new[4] = "line 4 edited\n"
    assert map_line(old, new, 4) == 4


def test_completely_different_file_clamps() -> None:
    old = lines(100)
    new = lines(5, "other")
    for line in (0, 3, 50, 99):
        assert 0 <= map_line(old, new, line) < 5
    assert map_line(old, new, 2) == 2


def test_out_of_range_and_empty_inputs() -> None:
    old = lines(5)
    assert map_line(old, old, 99) == 4
    assert map_line(old, old, -3) == 0
    assert map_line(old, [], 3) == 0
    assert map_line([], lines(3), 0) == 0
    assert map_line([], [], 0) == 0


def test_truncated_file_clamps_to_last_line() -> None:
    old = lines(20)
    new = old[:5]
    assert map_line(old, new, 15) == 4


def test_map_is_monotonic_and_in_range_random() -> None:
    rnd = random.Random(1234)
    for _ in range(50):
        old = [f"{rnd.randrange(20)}\n" for _ in range(rnd.randrange(0, 60))]
        new = list(old)
        for _ in range(rnd.randrange(0, 6)):
            op = rnd.randrange(3)
            pos = rnd.randrange(len(new) + 1)
            if op == 0:
                new.insert(pos, f"ins {rnd.random()}\n")
            elif op == 1 and new:
                del new[min(pos, len(new) - 1)]
            elif new:
                new[min(pos, len(new) - 1)] = "changed\n"
        m = LineMap(old, new)
        mapped = [m(i) for i in range(len(old))]
        assert all(0 <= x < max(1, len(new)) for x in mapped)
        assert mapped == sorted(mapped)


@pytest.mark.parametrize("n", [20_000])
def test_large_file_small_edit_is_fast(n: int) -> None:
    import time

    old = lines(n)
    new = [*old[:100], "inserted\n", *old[100:]]
    t = time.perf_counter()
    m = LineMap(old, new)
    assert m(n - 1) == n
    assert time.perf_counter() - t < 0.5


def test_line_map_matches_difflib_on_unambiguous_edits() -> None:
    # W-3: LineMap uses the gutter's diff instead of difflib; for edits whose alignment is
    # unambiguous (unique lines) both agree on every line
    import difflib
    import random

    from untitled3000.core.reload import line_map_for

    rnd = random.Random(3)
    for _ in range(30):
        old = [f"line {i}" for i in range(rnd.randrange(1, 80))]
        new = list(old)
        for _ in range(rnd.randrange(0, 6)):
            k = rnd.randrange(len(new) + 1)
            r = rnd.random()
            if r < 0.4 and new:
                del new[min(k, len(new) - 1)]
            elif r < 0.7:
                new.insert(k, f"new {rnd.random()}")
            elif new:
                new[min(k, len(new) - 1)] += " edited"
        m = line_map_for("\n".join(old), "\n".join(new))

        def ref(line: int, old: list[str] = old, new: list[str] = new) -> int:
            sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if i1 <= line < i2:
                    if tag == "equal":
                        return j1 + line - i1
                    if tag == "replace":
                        return min(j1 + min(line - i1, j2 - j1 - 1), max(len(new) - 1, 0))
                    return min(j1, max(len(new) - 1, 0))
            return 0

        for line in range(len(old)):
            if new:
                assert m(line) == ref(line), (old, new, line)


def test_line_map_of_a_big_file_with_repeated_lines_is_fast() -> None:
    import random
    import time

    from untitled3000.core.reload import line_map_for

    rnd = random.Random(1)
    pool = ["", "    return result", "        pass", "    }", "        self.x = x"]
    old = [
        pool[i % 5] if i % 3 == 0 else f"    v_{i % 5000} = f(x_{i % 97})" for i in range(36_000)
    ]
    new = list(old)
    for _ in range(600):
        k = rnd.randrange(len(new))
        new.insert(k, f"    inserted = {rnd.random()}")
    t = time.perf_counter()
    m = line_map_for("\n".join(old), "\n".join(new))
    took = time.perf_counter() - t
    assert m(len(old) - 1) == len(new) - 1
    assert took < 0.5  # difflib: ~1 s here (36 000 lines, 1 MB)
