"""Expanding the gaps of a hunks-only document (``core.diffdoc``, *Expanding gaps*): which
lines a click yields (old / new numbers, what remains), loading a gap whole, the end of the
file, a rename's old-side numbers, and the page's wire flags."""

from __future__ import annotations

import difflib

from untitled3000.core.diffdoc import (
    EXPAND_STEP,
    FLAG_GAP_ABOVE,
    FLAG_GAP_BELOW,
    DiffDocument,
    count_lines,
    expand_step,
    from_hunks,
    head_matches,
    lines_after,
)
from untitled3000.core.gitdiff import FileDiff, parse_diff

OLD = [f"line {i}" for i in range(1, 101)]
NEW = list(OLD)
NEW[29] = "line 30 changed"  # hunk 1: lines 27-33
NEW.insert(60, "inserted")  # hunk 2: new lines 58-64
NEW[96] = "line 96 changed"  # hunk 3: ends 4 lines before the end -> a tail of 1 line


def _fd(
    old: list[str], new: list[str], path: str = "a.txt", old_path: str | None = None
) -> FileDiff:
    body = "".join(x + "\n" for x in difflib.unified_diff(old, new, n=3, lineterm=""))
    body = body[body.index("@@") :]
    head = f"diff --git a/{old_path or path} b/{path}\n--- a/{old_path or path}\n+++ b/{path}\n"
    return parse_diff((head + body).encode())[0]


def _text(lines: list[str]) -> str:
    return "".join(x + "\n" for x in lines)


def _kinds(doc: DiffDocument) -> list[tuple[str, int | None, int | None]]:
    return [(r.kind, r.old, r.new) for r in doc.rows]


def _gaps(doc: DiffDocument) -> list[tuple[int, int, int]]:
    return [(r.gap_key, r.gap, r.gap_new) for r in doc.rows if r.kind == "gap"]


def test_patch_only_gaps_have_keys_and_directions() -> None:
    fd = _fd(OLD, NEW)
    assert len(fd.hunks) == 3
    doc = from_hunks(None, None, fd, expand={})
    gaps = [r for r in doc.rows if r.kind == "gap"]
    assert [(g.gap_key, g.gap_above, g.gap_below) for g in gaps] == [
        (0, False, True),
        (1, True, True),
        (2, True, True),
    ]
    assert not doc.complete


def test_unknown_end_gap_only_when_asked_and_the_hunk_has_full_context() -> None:
    fd = _fd(OLD, NEW)
    plain = from_hunks(None, None, fd, expand={})
    assert plain.rows[-1].kind != "gap"
    doc = from_hunks(None, None, fd, expand={}, open_end=True)
    tail = doc.rows[-1]
    assert (tail.kind, tail.gap, tail.gap_key, tail.gap_above, tail.gap_below) == (
        "gap",
        -1,
        3,
        True,
        False,
    )
    # the file ends inside the last hunk's context (fewer than 3 lines after the change)
    short = list(NEW)
    short[-1] = "last changed"
    fd2 = _fd(NEW, short)
    assert from_hunks(None, None, fd2, expand={}, open_end=True).rows[-1].kind != "gap"


def test_wire_flags_only_when_expandable() -> None:
    fd = _fd(OLD, NEW)
    doc = from_hunks(None, None, fd, expand={})
    off = [r for r in doc.to_wire()["rows"] if r[0] == "gap"]
    assert all(r[4] == 0 for r in off)
    on = [r for r in doc.to_wire(expandable=True)["rows"] if r[0] == "gap"]
    assert on[0][4] == FLAG_GAP_BELOW
    assert on[1][4] == FLAG_GAP_ABOVE | FLAG_GAP_BELOW
    assert on[0][6] == [26, 26]


def test_load_ten_down_from_the_hunk_above() -> None:
    fd = _fd(OLD, NEW)
    base = from_hunks(None, _text(NEW), fd, expand={})
    gap1 = _gaps(base)[1]
    assert gap1[1:] == (24, 24)  # lines 34-57 (new) are between hunks 1 and 2
    doc = from_hunks(None, _text(NEW), fd, expand={1: (EXPAND_STEP, 0)})
    rows = doc.rows
    first_hunk_end = doc.hunks[0].last
    loaded = rows[first_hunk_end + 1 : first_hunk_end + 11]
    assert [(r.kind, r.old, r.new, r.hunk) for r in loaded][:2] == [
        (" ", 34, 34, None),
        (" ", 35, 35, None),
    ]
    assert loaded[-1].text == "line 43" and loaded[-1].new == 43
    assert rows[first_hunk_end + 11].kind == "gap"
    assert _gaps(doc)[1][1:] == (14, 14)


def test_load_ten_up_from_the_hunk_below() -> None:
    fd = _fd(OLD, NEW)
    doc = from_hunks(None, _text(NEW), fd, expand={1: (0, EXPAND_STEP)})
    # the gap is still there (14 lines left); the ten lines above hunk 2 follow it
    gap_i = next(i for i, r in enumerate(doc.rows) if r.kind == "gap" and r.gap_key == 1)
    assert doc.rows[gap_i].gap == 14
    after = doc.rows[gap_i + 1 : gap_i + 11]
    assert [r.new for r in after] == list(range(48, 58))
    # old numbers: hunk 2 inserts one line, so lines before it have equal old / new numbers
    assert [r.old for r in after] == list(range(48, 58))
    assert doc.rows[gap_i + 11].kind in "+- "  # the hunk's own rows go on
    assert doc.rows[gap_i + 11].hunk is not None


def test_both_directions_and_load_all_remove_the_gap_row() -> None:
    fd = _fd(OLD, NEW)
    both = from_hunks(None, _text(NEW), fd, expand={1: (10, 10)})
    assert _gaps(both)[1][1:] == (4, 4)
    whole = from_hunks(None, _text(NEW), fd, expand={1: (10, 10)})
    assert whole.hunks[0].last < whole.hunks[1].first
    everything = from_hunks(
        None,
        _text(NEW),
        fd,
        expand={0: (0, 1 << 30), 1: (1 << 30, 0), 2: (1 << 30, 0), 3: (1 << 30, 0)},
    )
    assert not any(r.kind == "gap" for r in everything.rows)
    assert everything.complete
    # every new line 1..101 shown exactly once, in order
    news = [r.new for r in everything.rows if r.new is not None]
    assert news == list(range(1, len(NEW) + 1))
    olds = [r.old for r in everything.rows if r.old is not None]
    assert olds == list(range(1, len(OLD) + 1))


def test_first_gap_loads_upwards_only_and_clamps() -> None:
    fd = _fd(OLD, NEW)
    # "from above" is meaningless before the first hunk: ignored
    doc = from_hunks(None, _text(NEW), fd, expand={0: (50, 10)})
    gap = _gaps(doc)[0]
    assert gap[1:] == (16, 16)
    first = doc.rows[0]
    assert first.kind == "gap" and first.gap_key == 0
    assert doc.rows[1].new == 17 and doc.rows[10].new == 26


def test_the_end_of_the_file_loads_downwards_and_shows_the_real_size() -> None:
    fd = _fd(OLD, NEW)
    total = count_lines(_text(NEW))
    assert lines_after(fd, total) == 1
    doc = from_hunks(None, _text(NEW), fd, expand={})
    tail = doc.rows[-1]
    assert (tail.kind, tail.gap_key, tail.gap, tail.gap_new) == ("gap", 3, 1, 1)
    # a bigger file: a long tail
    long_new = NEW + [f"tail {i}" for i in range(30)]
    long_old = OLD + [f"tail {i}" for i in range(30)]
    fd2 = _fd(long_old, long_new)
    d2 = from_hunks(None, _text(long_new), fd2, expand={len(fd2.hunks): (EXPAND_STEP, 0)})
    last_gap = d2.rows[-1]
    assert last_gap.kind == "gap" and last_gap.gap == lines_after(fd2, len(long_new)) - 10
    assert d2.rows[-11].new is not None and d2.rows[-11].kind == " "


def test_rename_keeps_old_side_numbers_from_the_hunks() -> None:
    old = [f"l{i}" for i in range(1, 41)]
    new = ["added 1", "added 2", *old]
    new[25] = "changed"
    fd = _fd(old, new, path="b.txt", old_path="a.txt")
    doc = from_hunks(None, _text(new), fd, expand={1: (3, 0)}, open_end=True)
    ctx = [r for r in doc.rows if r.kind == " " and r.hunk is None]
    assert ctx
    assert all(r.new is not None and r.old is not None and r.new - r.old == 2 for r in ctx)


def test_expand_step_rules() -> None:
    st = expand_step
    assert st((0, 0), "down", 50, above=True, below=True) == (10, 0)
    assert st((10, 0), "down", 40, above=True, below=True) == (20, 0)
    assert st((0, 0), "up", 50, above=True, below=True) == (0, 10)
    assert st((0, 0), "all", 50, above=True, below=True) == (50, 0)
    # a gap of at most one step is loaded whole by either arrow
    assert st((0, 0), "down", 7, above=True, below=True) == (7, 0)
    assert st((0, 0), "up", 10, above=True, below=True) == (0, 10)
    assert st((0, 0), "up", 11, above=True, below=True) == (0, 10)
    # the start of the file has no hunk above, the end no hunk below
    assert st((0, 0), "down", 50, above=False, below=True) == (0, 10)
    assert st((0, 0), "all", 50, above=False, below=True) == (0, 50)
    assert st((0, 0), "up", 50, above=True, below=False) == (10, 0)


def test_head_matches_checks_the_new_side_of_the_hunks() -> None:
    fd = _fd(OLD, NEW)
    assert head_matches(_text(NEW), fd)
    assert not head_matches(_text(OLD), fd)
    assert not head_matches("short\n", fd)
    assert head_matches("﻿" + _text(NEW), fd)  # a BOM is not a difference


def test_gaps_that_do_not_fit_the_text_stay_gaps() -> None:
    fd = _fd(OLD, NEW)
    doc = from_hunks(None, _text(NEW[:20]), fd, expand={1: (10, 0)})
    # the text is shorter than the hunks say: nothing is laid out, the gaps stay as they were
    assert not any(r.kind == " " and r.hunk is None for r in doc.rows)
