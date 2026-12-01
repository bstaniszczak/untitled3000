from __future__ import annotations

from untitled3000.core.fuzzy import fuzzy_filter, fuzzy_match


def test_subsequence_required() -> None:
    assert fuzzy_match("fs", "File: Save") is not None
    assert fuzzy_match("sf", "File: Save") is None
    assert fuzzy_match("xyz", "File: Save") is None


def test_empty_query_matches_everything() -> None:
    m = fuzzy_match("", "anything")
    assert m is not None
    assert m.positions == ()


def test_prefers_word_boundaries() -> None:
    m = fuzzy_match("fs", "File: Save")
    assert m is not None
    assert m.positions == (0, 6)


def test_positions_are_valid_and_in_order() -> None:
    for q, c in [("tcom", "Toggle Comment"), ("pal", "Command Palette"), ("ab", "aXbab")]:
        m = fuzzy_match(q, c)
        assert m is not None
        assert list(m.positions) == sorted(m.positions)
        assert "".join(c[p].lower() for p in m.positions) == q


def test_ranking_boundary_beats_scattered() -> None:
    items = ["Selection: Split Into Lines", "File: Save", "View: Toggle Side Bar"]
    ranked = [t for t, _ in fuzzy_filter("save", items)]
    assert ranked[0] == "File: Save"


def test_ranking_consecutive_beats_gaps() -> None:
    items = ["s_a_v_e_x", "savex"]
    ranked = [t for t, _ in fuzzy_filter("save", items)]
    assert ranked[0] == "savex"


def test_camel_case_boundaries() -> None:
    items = ["MainFrame.py", "manifest.json"]
    ranked = [t for t, _ in fuzzy_filter("mf", items)]
    assert ranked[0] == "MainFrame.py"


def test_path_mode_prefers_basename() -> None:
    items = ["src/editor/view.py", "src/view/editor.py"]
    ranked = [t for t, _ in fuzzy_filter("editor", items, path=True)]
    assert ranked[0] == "src/view/editor.py"


def test_spaces_ignored_in_non_path_mode() -> None:
    assert fuzzy_match("tog com", "Toggle Comment") is not None


def test_filter_limit_and_stable_order() -> None:
    items = ["aa", "ab", "ac", "ad"]
    out = fuzzy_filter("a", items, limit=2)
    assert len(out) == 2
    assert [t for t, _ in out] == ["aa", "ab"]


def test_path_mode_exact_stem_beats_longer_name() -> None:
    items = ["bench/goto_anything.py", "src/core/goto.py", "docs/goto-notes.md"]
    ranked = [t for t, _ in fuzzy_filter("goto", items, path=True)]
    assert ranked[0] == "src/core/goto.py"


def test_prepared_matches_fuzzy_match() -> None:
    from untitled3000.core.fuzzy import match_prepared, prepare

    for q, c in [("view", "ui/views/x/view.py"), ("mf", "MainFrame.py"), ("ab", "x/b/a")]:
        for path in (False, True):
            assert match_prepared(q, prepare(c, path=path)) == fuzzy_match(q, c, path=path)


def test_length_changing_lowercase_does_not_break_matching() -> None:
    # "İ".lower() is two code points; positions must still index the candidate.
    from untitled3000.core.fuzzy import fold_case

    assert fold_case("İstanbul.py") == "istanbul.py"
    assert len(fold_case("aİbİc")) == 5
    for path in (False, True):
        for q in ("ist", "İst", "py", "İ", "x"):
            m = fuzzy_match(q, "dir/İstanbul_İzmir.py", path=path)
            if m is not None:
                assert all(0 <= p < len("dir/İstanbul_İzmir.py") for p in m.positions)
    m = fuzzy_match("iz", "İzmir")
    assert m is not None and m.positions == (0, 1)
    assert [it for it, _ in fuzzy_filter("st", ["İstanbul", "x"])] == ["İstanbul"]
