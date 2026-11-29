"""core/patch_lines: rows of a diff tab ↔ review comment lines (vectors in
tests/vectors/patch_lines/ cover the cases; these check the API and agree with
core.gitdiff on generated diffs)."""

from __future__ import annotations

import difflib
import random

import pytest

from untitled3000.core.gitdiff import parse_diff
from untitled3000.core.patch_lines import PatchFile, RangeError, parse_patch_text

DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,3 +1,3 @@\n"
    " a\n"
    "-b\n"
    "+B\n"
    " c\n"
    "@@ -10,2 +10,2 @@\n"
    "-x\n"
    "+X\n"
    " y\n"
)


def test_rows_sides_and_numbers() -> None:
    m = parse_patch_text(DIFF)
    assert m.files == (PatchFile("src/app.py", "src/app.py"),)
    assert [m.at(r) is None for r in range(4)] == [True] * 4
    ctx, removed, added = m.at(4), m.at(5), m.at(6)
    assert ctx is not None and (ctx.side, ctx.line, ctx.old_line, ctx.new_line) == ("new", 1, 1, 1)
    assert removed is not None
    assert (removed.side, removed.line, removed.new_line) == ("old", 2, None)
    assert added is not None and (added.side, added.line, added.old_line) == ("new", 2, None)
    assert m.at(-1) is None and m.at(99) is None


def test_selection_and_its_errors() -> None:
    m = parse_patch_text(DIFF)
    r = m.selection(6, 5)  # any order
    assert (r.start.side, r.start.line, r.end.side, r.end.line) == ("old", 2, "new", 2)
    assert r.is_range and not m.selection(4, 4).is_range
    with pytest.raises(RangeError) as e:
        m.selection(6, 9)
    assert e.value.code == "crosses_hunks" and "one hunk" in e.value.message
    with pytest.raises(RangeError) as e:
        m.selection(1, 1)
    assert e.value.code == "not_in_diff" and "line 2" in e.value.message


def test_find_is_the_way_back() -> None:
    m = parse_patch_text(DIFF)
    for pl in m.rows:
        if pl is not None:
            found = m.find(pl.file, pl.side, pl.line)
            assert found is not None and found.row == pl.row


def _numbers_from_gitdiff(text: str) -> list[tuple[str, int | None, int | None]]:
    out: list[tuple[str, int | None, int | None]] = []
    for fd in parse_diff(text.encode()):
        for h in fd.hunks:
            out.extend((ln.kind, ln.old_lineno, ln.new_lineno) for ln in h.lines)
    return out


@pytest.mark.parametrize("seed", range(20))
def test_agrees_with_gitdiff_on_random_diffs(seed: int) -> None:
    rnd = random.Random(seed)
    parts: list[str] = []
    for k in range(rnd.randint(1, 3)):
        old = [f"line {i}" for i in range(rnd.randint(0, 40))]
        new = list(old)
        for _ in range(rnd.randint(1, 6)):
            op = rnd.choice("ird")
            at = rnd.randint(0, len(new))
            if op == "i" or not new:
                new.insert(at, f"new {rnd.random():.4f}")
            elif op == "d":
                del new[min(at, len(new) - 1)]
            else:
                new[min(at, len(new) - 1)] = f"changed {rnd.random():.4f}"
        body = list(
            difflib.unified_diff(
                [s + "\n" for s in old],
                [s + "\n" for s in new],
                f"a/f{k}.txt",
                f"b/f{k}.txt",
                n=rnd.randint(0, 3),
            )
        )
        if body:
            parts.append(f"diff --git a/f{k}.txt b/f{k}.txt\n" + "".join(body))
    text = "".join(parts)
    m = parse_patch_text(text)
    got = [(pl.kind, pl.old_line, pl.new_line) for pl in m.rows if pl is not None]
    assert got == _numbers_from_gitdiff(text)
    assert len(m.files) == len(parts)
