from __future__ import annotations

import pytest

from untitled3000.core.conflicts import LineRange, find_conflicts, resolve, resolve_all

MERGE = "head\n<<<<<<< HEAD\nours 1\nours 2\n=======\ntheirs 1\n>>>>>>> feature/x\ntail\n"

DIFF3 = (
    "<<<<<<< ours label\r\n"
    "ours\r\n"
    "||||||| merged common ancestors\r\n"
    "base\r\n"
    "=======\r\n"
    "theirs\r\n"
    ">>>>>>> theirs label\r\n"
)


def test_find_merge_style() -> None:
    (c,) = find_conflicts(MERGE)
    assert (c.start, c.separator, c.end) == (1, 4, 6)
    assert c.ours == LineRange(2, 4) and len(c.ours) == 2
    assert c.theirs == LineRange(5, 6)
    assert c.base is None and c.base_marker is None
    assert (c.ours_label, c.theirs_label) == ("HEAD", "feature/x")
    assert c.lines == LineRange(1, 7)


def test_find_diff3_crlf() -> None:
    (c,) = find_conflicts(DIFF3)
    assert c.base == LineRange(3, 4) and c.base_marker == 2
    assert c.base_label == "merged common ancestors"
    assert c.ours == LineRange(1, 2) and c.theirs == LineRange(5, 6)
    assert c.ours_label == "ours label" and c.theirs_label == "theirs label"


def test_resolve_choices() -> None:
    (c,) = find_conflicts(MERGE)
    assert resolve(MERGE, c, "ours") == "head\nours 1\nours 2\ntail\n"
    assert resolve(MERGE, c, "theirs") == "head\ntheirs 1\ntail\n"
    assert resolve(MERGE, c, "both") == "head\nours 1\nours 2\ntheirs 1\ntail\n"
    with pytest.raises(ValueError):
        resolve(MERGE, c, "base")
    (d,) = find_conflicts(DIFF3)
    assert resolve(DIFF3, d, "base") == "base\r\n"
    assert resolve(DIFF3, d, "both") == "ours\r\ntheirs\r\n"


def test_multiple_and_resolve_all() -> None:
    text = MERGE + MERGE.replace("HEAD", "HEAD2")
    cs = find_conflicts(text)
    assert [c.start for c in cs] == [1, 9]
    assert resolve_all(text, "theirs") == "head\ntheirs 1\ntail\n" * 2
    # resolving the second keeps the first block's lines intact
    assert find_conflicts(resolve(text, cs[1], "ours")) == [cs[0]]
    assert resolve_all(text + DIFF3, "base").endswith("base\r\n")


def test_empty_sides_and_no_final_newline() -> None:
    text = "<<<<<<< a\n=======\nonly theirs\n>>>>>>> b"
    (c,) = find_conflicts(text)
    assert len(c.ours) == 0
    assert resolve(text, c, "ours") == ""
    assert resolve(text, c, "theirs") == "only theirs\n"
    text2 = "<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n"
    (c2,) = find_conflicts(text2)
    assert resolve(text2, c2, "both") == "x\ny\n"


def test_malformed_blocks_are_skipped() -> None:
    assert find_conflicts("<<<<<<< a\nno end\n=======\n") == []
    assert find_conflicts("<<<<<<< a\nno separator\n>>>>>>> b\n") == []
    # a marker of the wrong size or glued text is not a marker
    assert find_conflicts("<<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n") == []
    assert find_conflicts("<<<<<<<a\nx\n=======\ny\n>>>>>>> b\n") == []
    # an unterminated block followed by a good one: the good one is found
    text = "<<<<<<< broken\nx\n" + MERGE
    (c,) = find_conflicts(text)
    assert c.start == 3 and c.ours_label == "HEAD"
    # "=======" inside ours of a diff3 block before the base marker is the separator
    assert find_conflicts("plain text\n=======\n") == []


def test_marker_size() -> None:
    text = "<<<<<<<<<< a\nx\n==========\ny\n>>>>>>>>>> b\n"
    assert find_conflicts(text) == []
    (c,) = find_conflicts(text, marker_size=10)
    assert resolve(text, c, "theirs") == "y\n"
