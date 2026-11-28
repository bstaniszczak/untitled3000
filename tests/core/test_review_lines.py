"""core.review_lines: line maps between file versions, diff line lookup, GitLab positions."""

from __future__ import annotations

from untitled3000.core.gitdiff import parse_diff
from untitled3000.core.review_lines import (
    LineMap,
    MappedLine,
    blocks_from_hunks,
    find_diff_line,
    gitlab_positions,
    old_line_outside_hunks,
)


def _lines(n: int) -> list[str]:
    return [f"line {i}" for i in range(1, n + 1)]


def _text(ls: list[str]) -> str:
    return "".join(f"{x}\n" for x in ls)


BASE = _lines(20)
# line 3 modified, 2 lines inserted after 10, line 15 removed
HEAD = [*BASE[:2], "line three", *BASE[3:10], "new a", "new b", *BASE[10:14], *BASE[15:]]

PATCH = b"""diff --git a/f.txt b/f.txt
--- a/f.txt
+++ b/f.txt
@@ -1,6 +1,6 @@
 line 1
 line 2
-line 3
+line three
 line 4
 line 5
 line 6
@@ -8,10 +8,11 @@
 line 8
 line 9
 line 10
+new a
+new b
 line 11
 line 12
 line 13
 line 14
-line 15
 line 16
 line 17
 line 18
"""


def test_forward_and_backward_from_texts() -> None:
    lm = LineMap.from_texts(_text(BASE), _text(HEAD))
    assert lm.forward(1) == MappedLine(1, True)
    assert lm.forward(3) == MappedLine(3, False)  # modified: same place, not exact
    assert lm.forward(10) == MappedLine(10, True)
    assert lm.forward(11) == MappedLine(13, True)  # shifted by the 2 inserted lines
    assert lm.forward(15) == MappedLine(17, False)  # removed: the line that follows now
    assert lm.forward(16) == MappedLine(17, True)
    assert lm.forward(20) == MappedLine(21, True)
    # back from head to base
    assert lm.backward(11) == MappedLine(11, False)  # "new a" is not in the base
    assert lm.backward(13) == MappedLine(11, True)
    assert lm.backward(21) == MappedLine(20, True)
    assert lm.changed_in_b(11) and lm.changed_in_b(3) and not lm.changed_in_b(13)


def test_from_hunks_matches_from_texts() -> None:
    (fd,) = parse_diff(PATCH)
    hl = LineMap.from_hunks(fd.hunks)
    tl = LineMap.from_texts(_text(BASE), _text(HEAD))
    for line in range(1, 21):
        assert hl.forward(line) == tl.forward(line), line
    for line in range(1, 22):
        assert hl.backward(line) == tl.backward(line), line
    assert blocks_from_hunks(fd.hunks) == [(2, 3, 2, 3), (10, 10, 10, 12), (14, 15, 16, 16)]


def test_new_file_and_deleted_file_hunks() -> None:
    added = parse_diff(
        b"diff --git a/n b/n\nnew file mode 100644\n--- /dev/null\n+++ b/n\n"
        b"@@ -0,0 +1,2 @@\n+a\n+b\n"
    )[0]
    assert blocks_from_hunks(added.hunks) == [(0, 0, 0, 2)]
    lm = LineMap.from_hunks(added.hunks)
    assert lm.backward(2) == MappedLine(1, False)
    removed = parse_diff(
        b"diff --git a/n b/n\ndeleted file mode 100644\n--- a/n\n+++ /dev/null\n"
        b"@@ -1,2 +0,0 @@\n-a\n-b\n"
    )[0]
    assert blocks_from_hunks(removed.hunks) == [(0, 2, 0, 0)]


def test_clamp_and_identity() -> None:
    lm = LineMap.from_texts("a\nb\nc\n", "a\n")
    assert lm.forward(3) == MappedLine(1, False)  # removed at the end: clamped to the last
    assert LineMap.identity().forward(7) == MappedLine(7, True)
    assert LineMap.from_texts("", "x\n").forward(1).line == 1


def test_crlf_buffer_against_lf_base() -> None:
    lm = LineMap.from_texts(_text(BASE), _text(BASE).replace("\n", "\r\n"))
    assert lm.blocks == ()
    assert lm.forward(12) == MappedLine(12, True)


def test_find_diff_line_and_outside_hunks() -> None:
    (fd,) = parse_diff(PATCH)
    ref = find_diff_line(fd.hunks, 11, "new")
    assert ref is not None and ref.line.kind == "+" and ref.line.text == "new a"
    ref = find_diff_line(fd.hunks, 15, "old")
    assert ref is not None and ref.line.kind == "-" and ref.hunk == 1
    ref = find_diff_line(fd.hunks, 13, "new")
    assert ref is not None and ref.line.kind == " " and ref.line.old_lineno == 11
    assert find_diff_line(fd.hunks, 7, "new") is None  # between the hunks
    assert old_line_outside_hunks(fd.hunks, 7) == 7
    assert old_line_outside_hunks(fd.hunks, 21) == 20


def test_gitlab_positions_follow_its_diff_parser() -> None:
    (fd,) = parse_diff(PATCH)
    pos = gitlab_positions(fd.hunks[1])
    kinds = [ln.kind for ln in fd.hunks[1].lines]
    assert kinds[:5] == [" ", " ", " ", "+", "+"]
    assert pos[:6] == [(8, 8), (9, 9), (10, 10), (11, 11), (11, 12), (11, 13)]
    i = kinds.index("-")
    assert pos[i] == (15, 17)  # removed old line 15; new counter stays at 17
    assert pos[i + 1] == (16, 17)
