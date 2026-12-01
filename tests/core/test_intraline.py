from __future__ import annotations

from untitled3000.core.intraline import MAX_CHARS, changes, tokens


def cut(s: str, spans: list[tuple[int, int]]) -> list[str]:
    """Span texts (offsets are UTF-16 code units)."""
    units = s.encode("utf-16-le", "surrogatepass")
    return [units[2 * a : 2 * (a + n)].decode("utf-16-le", "surrogatepass") for a, n in spans]


def test_tokens() -> None:
    assert tokens("foo_bar2 = 12+x  # é") == [
        "foo_bar2",
        " ",
        "=",
        " ",
        "12",
        "+",
        "x",
        "  ",
        "#",
        " ",
        "é",
    ]
    assert tokens("1x") == ["1", "x"]
    assert "".join(tokens("a\tb😀c")) == "a\tb😀c"
    assert tokens("") == []


def test_word_change() -> None:
    a, b = "value = compute(alpha, beta)", "value = compute(alpha, gamma)"
    sa, sb = changes(a, b)
    assert cut(a, sa) == ["beta"]
    assert cut(b, sb) == ["gamma"]


def test_equal_and_pure_insertions() -> None:
    assert changes("same", "same") == ([], [])
    sa, sb = changes("call(a, b)", "call(a, b, c)")
    assert sa == []
    assert cut("call(a, b, c)", sb) == [", c"]


def test_merge_across_one_whitespace_token() -> None:
    a, b = "x = old value here;", "x = new thing here;"
    sa, sb = changes(a, b)
    assert cut(a, sa) == ["old value"]  # "old", " ", "value" → one span
    assert cut(b, sb) == ["new thing"]
    # separated by two equal tokens (", ") → not merged
    a, b = "f(first, second, keep, keep2)", "f(one, two, keep, keep2)"
    sa, _sb = changes(a, b)
    assert cut(a, sa) == ["first", "second"]


def test_forty_percent_rule() -> None:
    # nearly everything differs → no spans (the whole line is the change)
    assert changes("alpha beta gamma", "one two three") == ([], [])
    assert changes("", "something") == ([], [])
    # equal part ≥ 40 % of the longer line → spans
    sa, sb = changes("aaaa bbbb", "aaaa cccc")  # equal "aaaa " = 5 of 9
    assert sa and sb
    # equal part just under 40 %: "ab " (3 chars) of 8 → none
    assert changes("ab xxxxx", "ab yyyyy") == ([], [])


def test_long_lines_get_no_spans() -> None:
    a = "x" * MAX_CHARS + " a"
    b = "x" * MAX_CHARS + " b"
    assert changes(a, b) == ([], [])
    at_limit_a = "y " * (MAX_CHARS // 2 - 1) + "a"
    at_limit_b = "y " * (MAX_CHARS // 2 - 1) + "b"
    assert len(at_limit_a) <= MAX_CHARS
    sa, sb = changes(at_limit_a, at_limit_b)
    assert cut(at_limit_a, sa) == ["a"] and cut(at_limit_b, sb) == ["b"]


def test_utf16_offsets_with_astral_and_multibyte() -> None:
    a = "s = '😀😀 żółw' + left"
    b = "s = '😀😀 żółw' + right"
    sa, sb = changes(a, b)
    # "s = '" = 5 units, two emoji = 4 units, " żółw' + " = 9 → the word starts at 18
    assert sa == [(18, 4)] and sb == [(18, 5)]
    assert cut(a, sa) == ["left"] and cut(b, sb) == ["right"]
    # a changed emoji is one token of two code units
    a, b = "icon = '😀' # smile", "icon = '😎' # smile"
    sa, sb = changes(a, b)
    assert sa == [(8, 2)] and sb == [(8, 2)]
    assert cut(b, sb) == ["😎"]
