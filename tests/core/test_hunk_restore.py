"""``core/hunk_restore``: revert rows of a computed diff in the new side's text."""

from __future__ import annotations

import random

import pytest

from untitled3000.core.diffdoc import DiffDocument, from_texts
from untitled3000.core.hunk_restore import (
    change_rows_in,
    editor_lines,
    hunk_header_index,
    hunk_rows,
    restore_rows,
    split_keep,
    unified_text,
)


def restore_hunk(old: str, new: str, hunk: int) -> str:
    doc = from_texts(old, new)
    return restore_rows(old, new, doc, hunk_rows(doc, hunk))


def test_split_keep() -> None:
    assert split_keep("") == []
    assert split_keep("a\n") == [("a", "\n")]
    assert split_keep("a\r\nb\rc") == [("a", "\r\n"), ("b", "\r"), ("c", "")]
    assert split_keep("a\n\n") == [("a", "\n"), ("", "\n")]


def test_one_hunk_of_two() -> None:
    old = "".join(f"l{i}\n" for i in range(30))
    new = old.replace("l2\n", "TWO\n").replace("l25\n", "TWENTYFIVE\n")
    doc = from_texts(old, new)
    assert len(doc.hunks) == 2
    assert restore_rows(old, new, doc, hunk_rows(doc, 0)) == old.replace("l25\n", "TWENTYFIVE\n")
    assert restore_rows(old, new, doc, hunk_rows(doc, 1)) == old.replace("l2\n", "TWO\n")
    assert restore_rows(old, new, doc, range(len(doc.rows))) == old


def test_pure_addition_is_removed_and_pure_deletion_comes_back() -> None:
    assert restore_hunk("a\nb\n", "a\nX\nb\n", 0) == "a\nb\n"
    assert restore_hunk("a\nX\nb\n", "a\nb\n", 0) == "a\nX\nb\n"


def test_hunk_at_the_start_and_at_the_end() -> None:
    assert restore_hunk("b\nc\n", "a\nb\nc\n", 0) == "b\nc\n"
    assert restore_hunk("a\nb\n", "a\nb\nc\n", 0) == "a\nb\n"
    assert restore_hunk("a\nb\nc\n", "b\nc\n", 0) == "a\nb\nc\n"
    assert restore_hunk("a\nb\nc\n", "a\nb\n", 0) == "a\nb\nc\n"


def test_crlf_stays_crlf_and_mixed_endings_are_kept_per_line() -> None:
    assert restore_hunk("a\r\nb\r\nc\r\n", "a\r\nB\r\nc\r\n", 0) == "a\r\nb\r\nc\r\n"
    old, new = "a\r\nb\nc\r\n", "a\r\nX\nc\r\n"
    assert restore_hunk(old, new, 0) == old  # the restored line brings its own ending


def test_last_line_without_newline() -> None:
    assert restore_hunk("a\nb", "a\nb\nc\n", 0) == "a\nb"
    assert restore_hunk("a\nb\n", "a\nb", 0) == "a\nb\n"
    assert restore_hunk("a\nb", "a\nB", 0) == "a\nb"
    # an unterminated old line restored above a line that stays gets the neighbour's ending
    old = "a\nz"
    new = "a\nq\nz\n"
    doc = from_texts(old, new)
    out = restore_rows(old, new, doc, [i for i, r in enumerate(doc.rows) if r.kind == "-"])
    assert out == "a\nz\nq\nz\n"  # no "zq": the restored "z" got a line ending


def test_selected_rows_only() -> None:
    old, new = "a\nb\nc\n", "a\nB\nC\nc\n"
    doc = from_texts(old, new)
    kinds = [r.kind + r.text for r in doc.rows]
    assert kinds == [" a", "-b", "+B", "+C", " c"]
    # only the added "C" is reverted
    assert restore_rows(old, new, doc, [3]) == "a\nB\nc\n"
    # only the removed "b" comes back (git-like partial: the "+B" stays)
    assert restore_rows(old, new, doc, [1]) == "a\nb\nB\nC\nc\n"
    # context rows and out-of-range rows are ignored
    assert restore_rows(old, new, doc, [0, 4, 99, -1]) == new


def test_empty_sides() -> None:
    assert restore_hunk("", "x\n", 0) == ""
    assert restore_hunk("x\n", "", 0) == "x\n"
    doc = from_texts("x\n", None)
    assert restore_rows("x\n", None, doc, [0]) == "x\n"


def test_a_document_of_other_texts_is_refused() -> None:
    doc = from_texts("a\nb\n", "a\nc\n")
    with pytest.raises(ValueError, match="no longer matches"):
        restore_rows("a\nb\n", "a\nd\n", doc, [1])
    with pytest.raises(ValueError):
        restore_rows("a\nq\n", "a\nc\n", doc, [1])
    with pytest.raises(ValueError):
        restore_rows("a\nb\n", "a\nc\nmore\n", doc, [1])


def test_ignore_whitespace_document() -> None:
    old, new = "a\n  b\nc\n", "a\nb\nX\n"
    doc = from_texts(old, new, ignore_whitespace=True)
    assert (
        restore_rows(old, new, doc, range(len(doc.rows))) == "a\nb\nc\n"
    )  # b only differed by blanks


def test_hunks_only_document_keeps_the_text_after_it() -> None:
    old = "".join(f"l{i}\n" for i in range(20))
    new = old.replace("l3\n", "X\n")
    doc = from_texts(old, new, context=1)
    assert not doc.complete
    assert restore_rows(old, new, doc, range(len(doc.rows))) == old


def test_hunk_rows_and_change_rows() -> None:
    doc = from_texts("a\nb\n", "a\nc\n")
    assert list(hunk_rows(doc, 0)) == list(range(doc.hunks[0].first, doc.hunks[0].last + 1))
    assert hunk_rows(doc, 5) == range(0)
    assert change_rows_in(doc, [3, 1, 1, 2, 77]) == [
        i for i in (1, 2, 3) if i < len(doc.rows) and doc.rows[i].kind in "+-"
    ]


def test_restoring_everything_gives_the_old_text_random() -> None:
    rnd = random.Random(7)
    eols = ["\n", "\r\n", "\n"]
    for _ in range(300):

        def make() -> str:
            n = rnd.randint(0, 9)
            parts = [rnd.choice("abcd") + rnd.choice(eols) for _ in range(n)]
            text = "".join(parts)
            if text and rnd.random() < 0.3:
                text = text.rstrip("\r\n")
            return text

        old, new = make(), make()
        doc = from_texts(old, new)
        assert restore_rows(old, new, doc, range(len(doc.rows))) == old, (old, new)
        for h in range(len(doc.hunks)):  # each hunk alone: lines are never glued together
            out = restore_rows(old, new, doc, hunk_rows(doc, h))
            assert sum(1 for c in out if c in "abcd") == len(split_keep(out)), (old, new, h)


def test_unified_text_and_hunk_header_index() -> None:
    old = "".join(f"l{i}\n" for i in range(30))
    new = old.replace("l2\n", "TWO\n").replace("l13\n", "THIRTEEN\n").rstrip("\n")
    doc = from_texts(old, new)
    text = unified_text(doc, "f (old)", "f (current)")
    lines = text.splitlines()
    assert lines[:2] == ["--- f (old)", "+++ f (current)"]
    assert sum(1 for x in lines if x.startswith("@@ ")) == len(doc.hunks) == 3
    assert "\\ No newline at end of file" in lines
    first = next(i for i, x in enumerate(lines) if x.startswith("@@ "))
    second = next(i for i, x in enumerate(lines) if x.startswith("@@ ") and i > first)
    assert hunk_header_index(lines, 0) is None
    assert hunk_header_index(lines, first) == 0
    assert hunk_header_index(lines, second - 1) == 0
    assert hunk_header_index(lines, second + 2) == 1
    assert unified_text(from_texts("a\n", "a\n"), "x", "y") == ""


def test_editor_lines_split_like_scintilla_not_like_splitlines() -> None:
    text = "a\x0cb\nc\u2028d\r\ne\x85f\rg\n"
    assert editor_lines(text) == ["a\x0cb", "c\u2028d", "e\x85f", "g"]
    assert len(text.splitlines()) > 4
    # the caret's line indexes the diff text the editor shows, whatever the content holds
    old = "".join(f"l{i}\n" for i in range(30))
    new = old.replace("l2\n", "T\x0cW\n").replace("l25\n", "ab\u2028cd\n")
    doc = from_texts(old, new)
    lines = editor_lines(unified_text(doc, "a", "b"))
    second = next(i for i, x in enumerate(lines) if x.startswith("@@ ") and i > 3)
    assert hunk_header_index(lines, second + 2) == 1
    # a caret on the second @@ line: with splitlines() it would land in the first hunk
    assert hunk_header_index(lines, second) == 1
    assert hunk_header_index(unified_text(doc, "a", "b").splitlines(), second) == 0


def test_unified_hunk_bodies_match_their_headers() -> None:
    import re

    old = "".join(f"l{i}\n" for i in range(29))
    new = old.replace("l15\n", "X\n").replace("l25\n", "Y\n").replace("l1\n", "Z\n")
    doc = from_texts(old, new)
    lines = unified_text(doc, "a", "b").splitlines()[2:]
    bodies: list[list[str]] = []
    for x in lines:
        if x.startswith("@@ "):
            bodies.append([])
        else:
            bodies[-1].append(x)
    assert len(bodies) == len(doc.hunks) >= 3
    heads = [re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", h.header) for h in doc.hunks]
    for body, m in zip(bodies, heads, strict=True):
        assert m is not None
        old_n = int(m.group(1) or 1)
        new_n = int(m.group(2) or 1)
        assert sum(1 for b in body if b[0] in " -") == old_n
        assert sum(1 for b in body if b[0] in " +") == new_n


def test_document_type_is_the_diffdoc() -> None:
    assert isinstance(from_texts("a", "b"), DiffDocument)
