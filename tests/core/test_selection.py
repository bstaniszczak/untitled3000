"""Multi-selection semantics (test-first). Positions are UTF-8 byte offsets."""

from __future__ import annotations

from untitled3000.core.selection import (
    SelectionState,
    add_caret_line,
    add_next,
    find_all,
    find_all_under,
    selections_from_changes,
    skip_next,
    undo_step,
    word_at,
)

TEXT = b"foo foobar Foo foo\nfoo_x foo\n"
#        0   4      11  15  19    25


def st(*sels: tuple[int, int], main: int = 0) -> SelectionState:
    return SelectionState(list(sels), main)


def regions(s: SelectionState) -> list[tuple[int, int]]:
    return sorted((min(a, c), max(a, c)) for a, c in s.sels)


def test_word_at() -> None:
    assert word_at(TEXT, 1) == (0, 3)
    assert word_at(TEXT, 3) == (0, 3)  # caret right after a word
    assert word_at(TEXT, 20) == (19, 24)  # foo_x
    assert word_at(b"a  b", 2) is None
    assert word_at("żółw x".encode(), 2) == (0, len("żółw".encode()))


def test_find_all_literal_and_whole_word() -> None:
    assert find_all(TEXT, b"foo", whole_word=False) == [
        (0, 3),
        (4, 7),
        (15, 18),
        (19, 22),
        (25, 28),
    ]
    assert find_all(TEXT, b"foo", whole_word=True) == [(0, 3), (15, 18), (25, 28)]
    assert find_all(b"aaaa", b"aa", whole_word=False) == [(0, 2), (2, 4)]  # non-overlapping


def test_alt_f3_empty_selection_whole_word_case_sensitive() -> None:
    s = find_all_under(TEXT, st((1, 1)))
    assert regions(s) == [(0, 3), (15, 18), (25, 28)]
    assert s.sels[s.main] == (0, 3)  # main stays where the caret was


def test_alt_f3_non_empty_literal() -> None:
    s = find_all_under(TEXT, st((0, 3)))
    assert regions(s) == [(0, 3), (4, 7), (15, 18), (19, 22), (25, 28)]  # not "Foo"


def test_ctrl_d_from_empty_caret_selects_word_then_whole_word_next() -> None:
    s = add_next(TEXT, st((1, 1)))
    assert regions(s) == [(0, 3)]
    assert s.whole_word
    s = add_next(TEXT, s)
    assert regions(s) == [(0, 3), (15, 18)]  # skips "foobar" (whole word) and "Foo" (case)
    assert s.sels[s.main] == (15, 18)
    s = add_next(TEXT, s)
    assert regions(s) == [(0, 3), (15, 18), (25, 28)]
    s2 = add_next(TEXT, s)  # all found → unchanged
    assert regions(s2) == regions(s)


def test_ctrl_d_from_selection_is_literal_and_wraps() -> None:
    s = add_next(TEXT, st((15, 18)))
    assert not s.whole_word
    assert regions(s) == [(15, 18), (19, 22)]
    s = add_next(TEXT, s)
    s = add_next(TEXT, s)  # wraps to the start
    assert regions(s) == [(0, 3), (15, 18), (19, 22), (25, 28)]


def test_ctrl_d_with_several_empty_carets_expands_all() -> None:
    s = add_next(TEXT, st((1, 1), (16, 16)))
    assert regions(s) == [(0, 3), (15, 18)]


def test_skip_replaces_last_added_with_next() -> None:
    s = add_next(TEXT, st((1, 1)))
    s = add_next(TEXT, s)  # foo@0, foo@15
    s = skip_next(TEXT, s)
    assert regions(s) == [(0, 3), (25, 28)]
    assert s.sels[s.main] == (25, 28)


def test_skip_on_single_selection_moves_it() -> None:
    s = skip_next(TEXT, st((0, 3)))
    assert regions(s) == [(4, 7)]


def test_undo_step_reverts_last_selection_change() -> None:
    s0 = st((1, 1))
    s1 = add_next(TEXT, s0)
    s2 = add_next(TEXT, s1)
    s3 = skip_next(TEXT, s2)
    assert regions(undo_step(s3)) == regions(s2)
    assert regions(undo_step(undo_step(s3))) == regions(s1)
    assert regions(undo_step(undo_step(undo_step(s3)))) == [(1, 1)]
    assert undo_step(s0) is s0  # nothing to undo


def test_add_caret_line_keeps_column_and_clamps() -> None:
    text = b"abcdef\nab\nabcdefgh\n"
    s = add_caret_line(text, st((4, 4)), down=True)  # line0 col4 → line1 col2 (clamped)
    assert regions(s) == [(4, 4), (9, 9)]
    s = add_caret_line(text, s, down=True)  # remembers wanted column 4 → line2 col4
    assert regions(s) == [(4, 4), (9, 9), (14, 14)]
    s = add_caret_line(text, st((14, 14)), down=False)
    assert regions(s) == [(9, 9), (14, 14)]
    assert regions(add_caret_line(text, st((1, 1)), down=False)) == [(1, 1)]  # top line


def test_selections_from_undo_of_multi_caret_typing() -> None:
    # typed "X" at 3 carets (0, 4, 8 before typing) → doc "Xab Xcd Xef"; undo deletes them,
    # Scintilla reports last-to-first: delete at 8, at 4, at 0 (each 1 byte)
    changes = [("delete", 8, 1), ("delete", 4, 1), ("delete", 0, 1)]
    assert selections_from_changes(changes) == [(0, 0), (3, 3), (6, 6)]


def test_selections_from_undo_restores_replaced_words() -> None:
    # Alt+F3 on "foo" x2 then typed "X": undo = delete X + re-insert foo, for each site
    # doc after undo: "foo bar foo" — sites at 0 and 8
    changes = [("delete", 6, 1), ("insert", 6, 3), ("delete", 0, 1), ("insert", 0, 3)]
    assert selections_from_changes(changes) == [(0, 3), (8, 11)]


def test_selections_from_changes_order_independent_shift() -> None:
    # first-to-first order with inserts shifting later regions
    changes = [("insert", 0, 2), ("insert", 5, 2)]
    assert selections_from_changes(changes) == [(0, 2), (5, 7)]
    assert selections_from_changes([]) == []


def test_add_caret_line_counts_characters_not_bytes() -> None:
    text = "żółw\nabcd\n".encode()
    caret = len("żó".encode())  # char column 2
    s = add_caret_line(text, st((caret, caret)), down=True)
    line1 = len("żółw\n".encode())
    assert regions(s)[-1] == (line1 + 2, line1 + 2)
