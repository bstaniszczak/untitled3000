from __future__ import annotations

import random

import pytest

from untitled3000.core.fuzzy import fuzzy_match
from untitled3000.core.goto import GotoKind, GotoMatcher, GotoQuery, parse_goto_query

# -- parsing ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("foo", GotoQuery(GotoKind.FILE, file="foo")),
        ("  main frame ", GotoQuery(GotoKind.FILE, file="mainframe")),
        ("src\\ui\\view", GotoQuery(GotoKind.FILE, file="src/ui/view")),
        ("foo:12", GotoQuery(GotoKind.FILE, file="foo", line=12)),
        ("foo:12:5", GotoQuery(GotoKind.FILE, file="foo", line=12, col=5)),
        ("foo:", GotoQuery(GotoKind.FILE, file="foo")),
        (":12", GotoQuery(GotoKind.LINE, line=12)),
        (":12:3", GotoQuery(GotoKind.LINE, line=12, col=3)),
        (":", GotoQuery(GotoKind.LINE)),
        ("@bar", GotoQuery(GotoKind.SYMBOL, symbol="bar")),
        ("@", GotoQuery(GotoKind.SYMBOL, symbol="")),
        ("foo@bar", GotoQuery(GotoKind.FILE, file="foo", symbol="bar")),
        ("#Widget", GotoQuery(GotoKind.WORKSPACE_SYMBOL, symbol="Widget")),
        ("C:\\src\\a.py:7", GotoQuery(GotoKind.FILE, file="C:/src/a.py", line=7)),
        ("C:", GotoQuery(GotoKind.FILE, file="C:")),
        ("", GotoQuery(GotoKind.FILE, file="")),
    ],
)
def test_parse(text: str, expected: GotoQuery) -> None:
    got = parse_goto_query(text)
    assert (got.kind, got.file, got.line, got.col, got.symbol) == (
        expected.kind,
        expected.file,
        expected.line,
        expected.col,
        expected.symbol,
    )
    assert got.raw == text


# -- ranking ---------------------------------------------------------------------------------

PATHS = [
    "src/untitled3000/ui/editor/view.py",
    "src/untitled3000/ui/views/sidebar/other.py",
    "src/untitled3000/review/helpers.py",
    "src/untitled3000/ui/main_frame.py",
    "src/untitled3000/core/manifest.json",
    "src/untitled3000/core/__init__.py",
    "src/untitled3000/ui/__init__.py",
    "tests/core/test_fuzzy.py",
    "src/untitled3000/core/fuzzy.py",
    "docs/fuzzy-notes.md",
    "README.md",
    "src/untitled3000/ui/palette.py",
    "bench/goto_anything.py",
    "src/untitled3000/core/goto.py",
]


def top(m: GotoMatcher, q: str, n: int = 1) -> list[str]:
    return [it.path for it in m.match(q)[:n]]


@pytest.mark.parametrize(
    ("query", "best"),
    [
        ("view", "src/untitled3000/ui/editor/view.py"),
        ("edview", "src/untitled3000/ui/editor/view.py"),
        ("mf", "src/untitled3000/ui/main_frame.py"),
        ("mainfr", "src/untitled3000/ui/main_frame.py"),
        ("fuzzy", "src/untitled3000/core/fuzzy.py"),
        ("tfuzzy", "tests/core/test_fuzzy.py"),
        ("readme", "README.md"),
        ("goto", "src/untitled3000/core/goto.py"),
        ("gotoany", "bench/goto_anything.py"),
        ("pal", "src/untitled3000/ui/palette.py"),
        ("ui/init", "src/untitled3000/ui/__init__.py"),
    ],
)
def test_ranking(query: str, best: str) -> None:
    assert top(GotoMatcher(PATHS), query) == [best]


def test_positions_highlight_basename() -> None:
    m = GotoMatcher(["src/views/x/view.py"])
    (it,) = m.match("view")
    assert [it.path[p] for p in it.positions] == list("view")
    assert min(it.positions) >= it.path.rfind("/") + 1


def test_fuzzy_basename_anchored_alignment() -> None:
    m = fuzzy_match("view", "ui/views/x/view.py", path=True)
    assert m is not None
    assert m.positions == (11, 12, 13, 14)
    m = fuzzy_match("uiview", "ui/views/x/view.py", path=True)
    assert m is not None
    assert m.positions[:2] == (0, 1) and m.positions[2:] == (11, 12, 13, 14)


def test_mru_boost_and_empty_query() -> None:
    paths = ["a/util_one.py", "b/util_two.py", "c/util_six.py"]
    m = GotoMatcher(paths, mru=["c/util_six.py", "b/util_two.py", "not/indexed.py"])
    res = m.match("util")
    assert res[0].path == "c/util_six.py" and res[0].mru
    assert res[1].path == "b/util_two.py"
    assert not res[2].mru
    assert [it.path for it in m.match("")] == ["c/util_six.py", "b/util_two.py"]
    m.set_mru([])
    assert m.match("") == []


def test_limit_and_no_match() -> None:
    m = GotoMatcher([f"dir/file{i}.txt" for i in range(100)], limit=10)
    assert len(m.match("file")) == 10
    assert len(m.match("file", limit=3)) == 3
    assert m.match("zzz") == []


def test_set_paths_version() -> None:
    m = GotoMatcher()
    m.set_paths(["a.py"], version=1)
    assert top(m, "a") == ["a.py"]
    m.set_paths(["b.py"], version=1)  # same version: ignored
    assert top(m, "a") == ["a.py"]
    m.set_paths(["b.py"], version=2)
    assert top(m, "a") == []
    assert top(m, "b") == ["b.py"]


def _synthetic(n: int, seed: int) -> list[str]:
    rnd = random.Random(seed)
    words = [
        "core",
        "ui",
        "view",
        "edit",
        "main",
        "frame",
        "fuzzy",
        "goto",
        "index",
        "search",
        "test",
        "util",
        "data",
        "model",
    ]
    out = set()
    while len(out) < n:
        parts = [rnd.choice(words) for _ in range(rnd.randint(1, 4))]
        name = "_".join(rnd.choice(words) for _ in range(rnd.randint(1, 2)))
        out.add("/".join(parts) + "/" + name + rnd.choice([".py", ".md", ".js"]))
    return sorted(out)


def test_incremental_narrowing_equals_fresh_match() -> None:
    paths = _synthetic(3000, 7)
    inc = GotoMatcher(paths, mru=paths[:5], score_limit=200)
    for q in ["mainview", "fuzzygotopy", "tuv", "indexmd", "corecore"]:
        inc.match("")
        for k in range(1, len(q) + 1):
            fresh = GotoMatcher(paths, mru=paths[:5], score_limit=200)
            assert inc.match(q[:k]) == fresh.match(q[:k]), q[:k]
    # deleting a character (not an extension) re-filters from scratch
    inc.match("mainv")
    fresh = GotoMatcher(paths, mru=paths[:5], score_limit=200)
    assert inc.match("maiv") == fresh.match("maiv")


def test_every_result_is_a_subsequence_match() -> None:
    paths = _synthetic(2000, 3)
    m = GotoMatcher(paths, limit=1000)
    for q in ["cv", "mainf", "u/v", "x"]:
        res = m.match(q)
        expect = {p for p in paths if fuzzy_match(q, p, path=True) is not None}
        assert {it.path for it in res} == expect
        for it in res:
            assert "".join(it.path[p].lower() for p in it.positions) == q


def test_candidate_cut_keeps_basename_prefix_matches() -> None:
    # 5000 paths containing "v" somewhere in a directory, a few with a basename "view..."
    paths = [f"dir{i}/vvv/sub/file{i}.txt" for i in range(5000)]
    paths += ["x/view.py", "y/z/viewer.js"]
    m = GotoMatcher(paths, score_limit=100)
    assert set(top(m, "view", 2)) == {"x/view.py", "y/z/viewer.js"}
    assert top(m, "v", 1)[0] in {"x/view.py", "y/z/viewer.js"}


def test_special_characters_in_query() -> None:
    m = GotoMatcher(["a/b[1].py", "c/d^e.txt", "f/g-h.md", "i/j.k"])
    assert top(m, "b[1]") == ["a/b[1].py"]
    assert top(m, "d^e") == ["c/d^e.txt"]
    assert top(m, "g-h") == ["f/g-h.md"]
    assert top(m, "j.k") == ["i/j.k"]


def test_goto_survives_length_changing_lowercase() -> None:
    m = GotoMatcher(["src/İstanbul.py", "src/main.py", "İ/İİ.txt"])
    assert [it.path for it in m.match("ist")] == ["src/İstanbul.py"]
    assert m.match("İİ")[0].path == "İ/İİ.txt"


def test_setting_the_same_mru_keeps_the_index(monkeypatch: pytest.MonkeyPatch) -> None:
    # W-12: Goto Anything sets the MRU on every keystroke; re-indexing walks every path
    m = GotoMatcher([f"p/{i}.py" for i in range(100)], mru=["p/3.py", "p/1.py"])
    calls: list[int] = []
    real = m._index_mru
    monkeypatch.setattr(m, "_index_mru", lambda: (calls.append(1), real())[1])
    m.set_mru(["p/3.py", "p/1.py"])
    assert calls == []
    m.set_mru(["p/1.py"])
    assert calls == [1]
    assert [it.path for it in m.match("")] == ["p/1.py"]
