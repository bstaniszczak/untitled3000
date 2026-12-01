from __future__ import annotations

import random
import time

import pytest

from untitled3000.core.line_changes import LineChange, diff_blocks, line_changes, split_lines


def lc(base: str, cur: str) -> list[tuple[str, int, int, int, int]]:
    return [(c.kind, c.start, c.end, c.base_start, c.base_end) for c in line_changes(base, cur)]


def test_split_lines_like_scintilla() -> None:
    assert split_lines("") == ([], False)
    assert split_lines("a") == (["a"], False)
    assert split_lines("a\n") == (["a"], True)
    assert split_lines("a\r\nb\rc\n") == (["a", "b", "c"], True)
    assert split_lines("\n\n") == (["", ""], True)


def test_no_changes_and_eol_styles() -> None:
    text = "a\nb\nc\n"
    assert lc(text, text) == []
    assert lc(text, text.replace("\n", "\r\n")) == []
    assert lc(text, text.replace("\n", "\r")) == []
    assert lc("", "") == []


def test_added_modified_deleted() -> None:
    base = "a\nb\nc\nd\ne\n"
    assert lc(base, "a\nb\nX\nc\nd\ne\n") == [("added", 2, 3, 2, 2)]
    assert lc(base, "a\nB\nc\nd\ne\n") == [("modified", 1, 2, 1, 2)]
    assert lc(base, "a\nb\nd\ne\n") == [("deleted", 2, 2, 2, 3)]
    assert lc(base, "b\nc\nd\ne\n") == [("deleted", 0, 0, 0, 1)]
    assert lc(base, "a\nb\nc\nd\n") == [("deleted", 4, 4, 4, 5)]  # after the last line
    assert lc(base, "a\nb\nc\nd\ne\nf\n") == [("added", 5, 6, 5, 5)]
    assert lc("", "x\ny\n") == [("added", 0, 2, 0, 0)]
    assert lc("x\ny\n", "") == [("deleted", 0, 0, 0, 2)]
    # replace two lines by three: one modified block
    assert lc(base, "a\nB\nC\nC2\nd\ne\n") == [("modified", 1, 4, 1, 3)]


def test_several_changes_in_order() -> None:
    lines = [f"{i}\n" for i in range(30)]
    base = "".join(lines)
    lines[3] = "three\n"
    lines[20] = "20\nnew\n"
    del lines[10]
    cur = "".join(lines)
    assert lc(base, cur) == [
        ("modified", 3, 4, 3, 4),
        ("deleted", 10, 10, 10, 11),
        ("added", 20, 21, 21, 21),
    ]


def test_final_newline_changes() -> None:
    # removing the final newline: the last line is modified
    assert lc("a\nb\n", "a\nb") == [("modified", 1, 2, 1, 2)]
    assert lc("a\nb", "a\nb\n") == [("modified", 1, 2, 1, 2)]
    # combined with a change of that line: still one block
    assert lc("a\nb\n", "a\nB") == [("modified", 1, 2, 1, 2)]
    # deleting the tail of a file and leaving the last line unterminated
    assert lc("a\nb\n", "a") == [("modified", 0, 1, 0, 2)]
    # base unterminated, tail deleted, current terminated: the deletion carries it
    assert lc("a\nb", "a\n") == [("deleted", 1, 1, 1, 2)]
    # added lines at the end of an unterminated base
    assert lc("a", "a\nb\n") == [("added", 1, 2, 1, 1)]


def test_duplicate_lines_without_unique_anchors() -> None:
    base = "}\n" * 50
    cur = "}\n" * 20 + "x\n" + "}\n" * 30
    assert lc(base, cur) == [("added", 20, 21, 20, 20)]


def test_blocks_reconstruct_current() -> None:
    rnd = random.Random(7)
    words = ["a", "b", "c", "", "}", "x = 1", "return"]
    for _ in range(200):
        a = [rnd.choice(words) for _ in range(rnd.randrange(0, 40))]
        b = list(a)
        for _ in range(rnd.randrange(0, 6)):
            op = rnd.randrange(3)
            k = rnd.randrange(len(b) + 1)
            if op == 0:
                b.insert(k, rnd.choice([*words, "new"]))
            elif op == 1 and b:
                del b[min(k, len(b) - 1)]
            elif b:
                b[min(k, len(b) - 1)] = "changed"
        blocks = diff_blocks(a, b)
        out: list[str] = []
        i = 0
        for i1, i2, j1, j2 in blocks:
            assert i <= i1 <= i2 and j1 <= j2
            out += a[i:i1]
            out += b[j1:j2]
            i = i2
        out += a[i:]
        assert out == b
        # equal stretches between blocks really are equal
        changes = line_changes("\n".join(a) + "\n" if a else "", "\n".join(b) + "\n" if b else "")
        assert all(isinstance(c, LineChange) for c in changes)


@pytest.mark.parametrize("n", [5000])
def test_speed_5k_lines(n: int) -> None:
    rnd = random.Random(1)
    base_lines = [f"    value_{i} = compute({i}, {rnd.randrange(1000)})" for i in range(n)]
    cur_lines = list(base_lines)
    for _ in range(5):
        k = rnd.randrange(n)
        cur_lines[k] += "  # edited"
    cur_lines.insert(100, "new line")
    del cur_lines[4000:4003]
    base = "\n".join(base_lines) + "\n"
    cur = "\r\n".join(cur_lines) + "\r\n"
    changes: list[LineChange] = []
    times: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        changes = line_changes(base, cur)
        times.append(time.perf_counter() - t0)
    # the best run: an algorithmic regression shows in every run, a busy CI runner not
    per_call = min(times)
    assert len(changes) == 7
    assert per_call < 0.030, f"{per_call * 1000:.1f} ms"
