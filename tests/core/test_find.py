from __future__ import annotations

import time

import pytest

from untitled3000.core.find import (
    MAX_MATCHES,
    FindError,
    FindQuery,
    FindTimeout,
    expand_replacement,
    find_all,
    next_match,
    replace_all,
)

TEXT = "Żółw foo FOO foobar\nżółw foo_x foo"


def spans(ms) -> list[tuple[int, int]]:
    return [(m.start, m.end) for m in ms]


def b(s: str) -> int:
    return len(s.encode())


def test_literal_case_insensitive_byte_offsets() -> None:
    ms = find_all(TEXT, FindQuery("foo"))
    assert len(ms) == 5
    assert ms[0].start == b("Żółw ")  # byte offset after multi-byte chars
    assert ms[0].end == b("Żółw foo")


def test_case_sensitive_and_whole_word() -> None:
    assert len(find_all(TEXT, FindQuery("foo", case_sensitive=True))) == 4
    ww = find_all(TEXT, FindQuery("foo", whole_word=True))
    assert [m.text for m in ww] == ["foo", "FOO", "foo"]  # not foobar / foo_x


def test_unicode_case_folding_and_word_boundaries() -> None:
    ms = find_all(TEXT, FindQuery("żółw", whole_word=True))
    assert [m.text for m in ms] == ["Żółw", "żółw"]
    assert ms[1].start == b("Żółw foo FOO foobar\n")


def test_regex_groups_and_errors() -> None:
    ms = find_all(TEXT, FindQuery(r"(f)(o+)", regex=True, case_sensitive=True))
    assert ms[0].groups == ("f", "oo")
    with pytest.raises(FindError):
        find_all(TEXT, FindQuery("(", regex=True))
    with pytest.raises(FindError):
        find_all(TEXT, FindQuery(""))


def test_range_restriction_in_bytes() -> None:
    start = b("Żółw foo ")
    end = b("Żółw foo FOO foobar")
    ms = find_all(TEXT, FindQuery("foo"), start=start, end=end)
    assert [m.text for m in ms] == ["FOO", "foo"]


def test_empty_regex_matches_do_not_loop() -> None:
    ms = find_all("a\nb\n", FindQuery("^", regex=True))
    assert spans(ms) == [(0, 0), (2, 2), (4, 4)]


def test_next_match_wraps_both_ways() -> None:
    ms = find_all("ab ab ab", FindQuery("ab"))

    def start(pos: int, forward: bool = True) -> int:
        m = next_match(ms, pos, forward=forward)
        assert m is not None
        return m.start

    assert start(0) == 0
    assert start(1) == 3
    assert start(7) == 0  # wrap
    assert next_match(ms, 7, wrap=False) is None
    assert start(3, forward=False) == 0
    assert start(0, forward=False) == 6  # wrap back


def test_replacement_templates() -> None:
    q = FindQuery(r"(\w+)@(\w+)", regex=True)
    m = find_all("x jan@host y", q)[0]
    assert expand_replacement(q, m, r"\2:\1") == "host:jan"
    assert expand_replacement(q, m, "$2:$1") == "host:jan"
    lit = FindQuery("a.b")
    m2 = find_all("xa.by", lit)[0]
    assert expand_replacement(lit, m2, r"$1\n") == r"$1\n"  # literal mode: as-is


def test_replace_all_pairs() -> None:
    pairs = replace_all("ółw ółw", FindQuery("ółw"), "X")
    assert [(m.start, m.end, r) for m, r in pairs] == [(0, 5, "X"), (6, 11, "X")]


def test_replace_all_has_no_match_limit() -> None:
    text = "," * 250_000
    assert len(replace_all(text, FindQuery(","), ";")) == 250_000
    assert len(find_all(text, FindQuery(","))) == MAX_MATCHES  # highlighting keeps its cap
    assert len(find_all(text, FindQuery(","), limit=None)) == 250_000


# -- time budget (W-7) ------------------------------------------------------------------------
def rx(pattern: str) -> FindQuery:
    return FindQuery(pattern, regex=True, case_sensitive=True)


def test_pathological_regex_gives_up_instead_of_hanging() -> None:
    t0 = time.monotonic()
    with pytest.raises(FindTimeout):
        find_all("a" * 60 + "b", rx("(a|aa)+$"), timeout=0.2)
    with pytest.raises(FindTimeout):
        replace_all("a" * 60 + "b", rx("(a|aa)+$"), "", timeout=0.2)
    assert time.monotonic() - t0 < 3.0


def test_deadline_bounds_the_whole_search() -> None:
    with pytest.raises(FindTimeout):
        find_all("x" * 100, FindQuery("x"), deadline=time.monotonic() - 1)


def test_many_quick_matches_are_not_a_timeout() -> None:
    # each step's timeout starts again after a chunk: a long run of cheap matches is fine
    text = "ab " * 300_000
    ms = find_all(text, rx(r"\w+"), limit=None, timeout=0.5)
    assert len(ms) == 300_000
    assert ms[-1].end == len(text) - 1


def test_chunk_restart_keeps_empty_match_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    import untitled3000.core.find as find_mod

    text = "ab\n\ncd x\n" * 50
    q = rx(r"\b|^$|x*")
    full = spans(find_all(text, q, limit=None))
    monkeypatch.setattr(find_mod, "_CHUNK", 3)
    assert spans(find_all(text, q, limit=None)) == full
