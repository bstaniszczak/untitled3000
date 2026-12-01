"""``core/diffview.py``: the pure rules of the diff view's host (titles, open targets,
stage selections, syntax runs, theme variables)."""

from __future__ import annotations

from untitled3000.core import diffview as rules
from untitled3000.core.diffdoc import DiffDocument, from_hunks, from_texts
from untitled3000.core.gitdiff import parse_diff

OLD = "".join(f"line {i}\n" for i in range(1, 11))
# line 3 changed, line 6 removed, "new" added after line 8
NEW = (
    OLD.replace("line 3\n", "line three\n")
    .replace("line 6\n", "")
    .replace("line 8\n", "line 8\nnew\n")
)
PATCH = b"""diff --git a/f.txt b/f.txt
index 1111111..2222222 100644
--- a/f.txt
+++ b/f.txt
@@ -1,10 +1,10 @@
 line 1
 line 2
-line 3
+line three
 line 4
 line 5
-line 6
 line 7
 line 8
+new
 line 9
 line 10
"""


def doc_and_fd() -> tuple[DiffDocument, object]:
    (fd,) = parse_diff(PATCH)
    doc = from_hunks(OLD, NEW, fd)
    assert doc.complete
    return doc, fd


def row(doc: DiffDocument, kind: str, text: str) -> int:
    return next(i for i, r in enumerate(doc.rows) if r.kind == kind and r.text == text)


def test_titles() -> None:
    assert rules.tab_title("src/a.py") == "DIFF: a.py"
    assert rules.tab_title("src/a.py", "staged") == "DIFF: a.py (staged)"
    assert rules.tab_title("a.py", rules.short_oid("abcdef0123456")) == "DIFF: a.py (abcdef0)"
    assert rules.tab_title("a.py", rules.range_label("main", "feature")) == (
        "DIFF: a.py (main…feature)"
    )


def test_rows_validation() -> None:
    assert rules.rows_of([0, 2, 1], 3) == [0, 2, 1]
    assert rules.rows_of([0, 3], 3) is None
    assert rules.rows_of([True], 3) is None
    assert rules.rows_of([], 3) is None
    assert rules.rows_of("1", 3) is None
    assert rules.range_rows([2, 0], 5) == [0, 1, 2]
    assert rules.range_rows([0, 5], 5) is None
    assert rules.range_rows(None, 5) is None


def test_selection_for_rows_and_hunks() -> None:
    doc, _fd = doc_and_fd()
    picked = [row(doc, "-", "line 3"), row(doc, "+", "line three"), row(doc, " ", "line 1")]
    sel = rules.selection_for(doc, rows=picked)
    assert sel == {0: frozenset({2, 3})}
    assert rules.selection_for(doc, rows=[row(doc, " ", "line 1")]) is None
    assert rules.selection_for(doc, hunk=0) == {0: None}
    assert rules.selection_for(doc, hunk=5) is None
    assert rules.hunk_at_row(doc, row(doc, " ", "line 2")) == 0
    computed = from_texts(OLD, NEW)
    assert rules.selection_for(computed, hunk=0) is None
    assert rules.without_staging(doc).to_wire()["hunks"][0]["stage"] is False


def test_open_line_maps_old_lines_to_new_ones() -> None:
    doc, _fd = doc_and_fd()
    assert rules.open_line(doc, "new", 4) == 4
    assert rules.open_line(doc, "old", 1) == 1  # context
    assert rules.open_line(doc, "old", 3) == 3  # paired with "line three"
    assert rules.open_line(doc, "old", 6) == 6  # removed: the next new line ("line 7")
    assert rules.open_line(doc, "old", 10) == 10
    deleted = from_texts("a\nb\n", "")
    assert rules.open_line(deleted, "old", 2) is None


def test_utf16_column_to_utf8() -> None:
    assert rules.utf16_to_utf8_column("abc", 2) == 2
    assert rules.utf16_to_utf8_column("żółw", 2) == 4
    assert rules.utf16_to_utf8_column("😀x", 2) == 4  # one astral char = 2 units, 4 bytes
    assert rules.utf16_to_utf8_column("😀x", 3) == 5
    assert rules.utf16_to_utf8_column("ab", 9) == 2


def test_discard_question() -> None:
    assert "DELETE" in rules.discard_question("x/a.txt", whole=True, untracked=True)
    assert "changes in a.txt" in rules.discard_question("a.txt", whole=True)
    assert "selected lines" in rules.discard_question("a.txt", whole=False, lines=True)


def test_style_runs_by_line_utf8_to_utf16() -> None:
    text = "ab cd\r\nżó x\n" + "y" * 30 + "\n"
    data = text.encode("utf-8")
    # style 1 for "ab", 0 for the rest of line 1, 2 for "żó" (4 bytes), 0 after
    styles = bytearray(len(data))
    styles[0:2] = b"\x01\x01"
    start2 = len(b"ab cd\r\n")
    styles[start2 : start2 + 4] = b"\x02" * 4
    table = {0: None, 1: 0, 2: 1}
    runs = rules.style_runs_by_line(text, bytes(styles), table, max_line=20)
    assert runs[0] == [(0, 2, 0)]
    assert runs[1] == [(0, 2, 1)]  # UTF-16 units of "żó"
    assert runs[2] is None  # longer than max_line
    # styles of another text: no runs at all
    assert rules.style_runs_by_line(text, b"\x00", table) == [None, None, None]


def test_runs_for_rows_and_wire() -> None:
    doc, _fd = doc_and_fd()
    old = [[(0, 4, 0)] for _ in range(10)]
    new = [[(0, 4, 1)] for _ in range(10)]
    runs = rules.runs_for_rows(doc, old, new)
    assert runs[row(doc, "-", "line 3")] == [(0, 4, 0)]
    assert runs[row(doc, "+", "line three")] == [(0, 4, 1)]
    assert runs[row(doc, " ", "line 1")] == [(0, 4, 1)]
    wire = doc.to_wire()
    rules.apply_runs(wire, runs)
    assert wire["rows"][row(doc, "-", "line 3")][6] == [[0, 4, 0]]
    msg = rules.runs_message({2: [(0, 1, 0)]})
    assert msg == [[2, [[0, 1, 0]]]]


def test_stageable() -> None:
    (fd,) = parse_diff(PATCH)
    assert rules.stageable(fd)
    mode = parse_diff(
        b"diff --git a/f b/f\nold mode 100644\nnew mode 100755\n" + PATCH.split(b"\n", 1)[1]
    )[0]
    assert mode.mode_changed and not rules.stageable(mode)
    assert rules.mode_label(mode) == "100644 → 100755"
    assert not rules.stageable(None)


def test_diff_theme_vars() -> None:
    dark = rules.diff_theme_vars(
        {"background": "#000000", "git_added": "#00ff00", "git_deleted": "#ff0000"}, True
    )
    assert dark["--diff-added-bg"] == "#002600"  # 15 % over black
    assert dark["--diff-removed-word"] == "#590000"  # 35 %
    assert set(dark) == {
        "--diff-added-bg",
        "--diff-removed-bg",
        "--diff-added-word",
        "--diff-removed-word",
        "--diff-filler",
        "--diff-hunk-bg",
    }
    own = rules.diff_theme_vars(
        {"diff_added_background": "#123456", "diff_selection": "#11223344"}, False
    )
    assert own["--diff-added-bg"] == "#123456"
    assert own["--diff-selection"] == "#11223344"
    assert own["--diff-removed-bg"].startswith("#")
    assert rules.blend("#ffffff80", "#000000", 1.0) == "#808080"
