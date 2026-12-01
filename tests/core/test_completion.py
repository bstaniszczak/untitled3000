from __future__ import annotations

import time
from typing import Any

import pytest

from untitled3000.core.completion import (
    CompletionFilter,
    CompletionItem,
    CompletionList,
    completion_edit,
    completion_item_from_lsp,
    completion_list_from_lsp,
    expand_snippet,
    filter_completions,
    kind_label,
    word_prefix,
    word_range,
)
from untitled3000.core.text_edits import apply_text_edits
from untitled3000.core.textpos import Pos, Span


def r(l1: int, c1: int, l2: int, c2: int) -> dict[str, Any]:
    return {"start": {"line": l1, "character": c1}, "end": {"line": l2, "character": c2}}


def S(l1: int, c1: int, l2: int, c2: int) -> Span:
    return Span(Pos(l1, c1), Pos(l2, c2))


def b(s: str) -> int:
    return len(s.encode())


# -- words -------------------------------------------------------------------------------


def test_word_prefix_unicode() -> None:
    line = "x = zażółć_1.gęś"
    assert word_prefix(line, b(line)) == (b("x = zażółć_1."), "gęś")
    assert word_prefix(line, b("x = zażółć_1")) == (4, "zażółć_1")
    assert word_prefix(line, b("x = ")) == (4, "")
    assert word_prefix("", 5) == (0, "")
    # a column inside a multi-byte character ignores the partial character
    assert word_prefix("ął", 1) == (1, "")


def test_word_range() -> None:
    line = "foo(bąr_baz, 1)"
    assert word_range(line, b("foo(bą")) == (4, b("foo(bąr_baz"))
    assert word_range(line, 0) == (0, 3)
    assert word_range(line, b(line)) == (b(line), b(line))


def test_kind_label() -> None:
    assert kind_label(2) == "method"
    assert kind_label(20) == "enum_member"
    assert kind_label(None) == "text"
    assert CompletionItem("x", kind=7).kind_label == "class"


# -- parsing -----------------------------------------------------------------------------


def test_item_from_lsp_variants() -> None:
    plain = completion_item_from_lsp({"label": "print", "kind": 3}, 4)
    assert plain.insert_text == "print" and plain.insert_range is None
    assert plain.filter_text == plain.sort_text == "print" and plain.index == 4

    te = completion_item_from_lsp(
        {
            "label": "zażółć",
            "textEdit": {"range": r(0, 2, 0, 4), "newText": "zażółć()"},
            "filterText": "zaz",
            "sortText": "0001",
            "additionalTextEdits": [{"range": r(0, 0, 0, 0), "newText": "import x\n"}],
            "commitCharacters": ["("],
            "tags": [1],
            "preselect": True,
            "labelDetails": {"detail": "(a)", "description": "mod"},
            "documentation": {"kind": "markdown", "value": "**Doc**"},
        }
    )
    assert te.insert_text == "zażółć()" and te.insert_range == S(0, 2, 0, 4)
    assert te.filter_text == "zaz" and te.sort_text == "0001"
    assert te.additional_edits[0].new_text == "import x\n"
    assert te.commit_characters == ("(",) and te.deprecated and te.preselect
    assert te.label_detail == "(a)" and te.label_description == "mod"
    assert te.documentation_text() == "Doc"

    ire = completion_item_from_lsp(
        {
            "label": "x",
            "insertTextFormat": 2,
            "textEdit": {"insert": r(0, 1, 0, 3), "replace": r(0, 1, 0, 6), "newText": "x($1)"},
        }
    )
    assert ire.is_snippet and ire.insert_range == S(0, 1, 0, 3)
    assert ire.replace_range == S(0, 1, 0, 6)


def test_list_with_item_defaults() -> None:
    cl = completion_list_from_lsp(
        {
            "isIncomplete": True,
            "itemDefaults": {
                "editRange": {"insert": r(1, 0, 1, 2), "replace": r(1, 0, 1, 5)},
                "insertTextFormat": 2,
                "commitCharacters": ["."],
            },
            "items": [
                {"label": "a", "textEditText": "a($0)"},
                {"label": "b", "insertTextFormat": 1, "insertText": "bb"},
                {"label": "c", "commitCharacters": []},
            ],
        }
    )
    assert cl.is_incomplete
    a, bb, c = cl.items
    assert a.insert_text == "a($0)" and a.is_snippet and a.insert_range == S(1, 0, 1, 2)
    assert a.replace_range == S(1, 0, 1, 5) and a.commit_characters == (".",)
    assert bb.insert_text == "bb" and not bb.is_snippet
    assert c.insert_text == "c" and c.commit_characters == ()
    plain_range = completion_list_from_lsp(
        {"items": [{"label": "q"}], "itemDefaults": {"editRange": r(0, 0, 0, 1)}}
    )
    assert plain_range.items[0].insert_range == S(0, 0, 0, 1)
    assert plain_range.items[0].replace_range is None
    assert completion_list_from_lsp(None) == CompletionList()
    assert len(completion_list_from_lsp([{"label": "x"}]).items) == 1


# -- filtering ---------------------------------------------------------------------------


def items(*labels: str, **kw: Any) -> list[CompletionItem]:
    return [completion_item_from_lsp({"label": lb, **kw}, i) for i, lb in enumerate(labels)]


def test_filter_by_prefix_fuzzy_and_sort_text() -> None:
    its = items("print", "property", "pass", "zażółć", "PrintError", "sprint")
    res = filter_completions(its, "    pr", Pos(0, 6))
    labels = [m.item.label for m in res.matches]
    assert "pass" not in labels and "zażółć" not in labels
    assert labels[0] in ("print", "property")
    assert set(labels) == {"print", "property", "PrintError", "sprint"}
    assert labels.index("sprint") > labels.index("print")
    top = res.matches[0]
    assert top.positions == (0, 1)
    assert filter_completions(its, "zaż", Pos(0, b("zaż"))).matches[0].item.label == "zażółć"


def test_filter_empty_prefix_uses_sort_text_and_preselect() -> None:
    its = [
        completion_item_from_lsp({"label": "b", "sortText": "2"}, 0),
        completion_item_from_lsp({"label": "a", "sortText": "3", "preselect": True}, 1),
        completion_item_from_lsp({"label": "c", "sortText": "1"}, 2),
    ]
    res = filter_completions(CompletionList(tuple(its), True), "x = ", Pos(0, 4))
    assert [m.item.label for m in res.matches] == ["c", "b", "a"]
    assert res.selected == 2 and res.rerequest


def test_filter_word_from_edit_range_and_filter_text() -> None:
    # server range starts at "@" (decorator completion); filterText includes it
    it = completion_item_from_lsp(
        {
            "label": "property",
            "filterText": "@property",
            "textEdit": {"range": r(0, 4, 0, 6), "newText": "@property"},
        }
    )
    res = filter_completions([it], "    @pro", Pos(0, 8))
    assert [m.item.label for m in res.matches] == ["property"]
    assert res.matches[0].positions == (0, 1, 2)  # highlight positions into the label
    assert filter_completions([it], "    @x", Pos(0, 6)).matches == ()


def test_filter_limit() -> None:
    its = items(*(f"name{i}" for i in range(200)))
    assert len(filter_completions(its, "n", Pos(0, 1)).matches) == 50
    assert len(filter_completions(its, "n", Pos(0, 1), limit=5).matches) == 5


def test_completion_filter_reuse_and_cut() -> None:
    noise = [f"x_a_b_{i}" for i in range(50)]
    its = items(*noise, "abc_target", "zabc")
    f = CompletionFilter(CompletionList(tuple(its), False), score_limit=5)
    assert len(f) == 52
    res = f.filter("ab", Pos(0, 2))
    labels = [m.item.label for m in res.matches]
    assert labels[0] == "abc_target"  # prefix tier survives the cut
    assert "zabc" in labels  # "contains" tier next
    assert len(labels) == 5
    res = f.filter("abc_t", Pos(0, 5))  # same filter, next keystroke
    assert [m.item.label for m in res.matches] == ["abc_target"]
    assert not res.rerequest


def test_filter_speed_5000_items() -> None:
    its = items(*(f"some_identifier_{i}_value" for i in range(5000)))
    t = time.perf_counter()
    filter_completions(its, "x = sid", Pos(0, 7))
    assert time.perf_counter() - t < 0.5


# -- snippets ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("snippet", "text", "caret", "selection"),
    [
        ("print($1)", "print()", 6, None),
        ("print(${1:value})$0", "print(value)", 11, (6, 11)),
        ("for ${1:x} in ${2:xs}:\n\t$0", "for x in xs:\n\t", 5, (4, 5)),
        ("a$0b$1c", "abc", 2, None),
        ("${2:second} ${1:first}", "second first", 12, (7, 12)),
        ("done$0", "done", 4, None),
        ("no stops", "no stops", 8, None),
        ("${1|ąę,b|}", "ąę", 4, (0, 4)),
        ("x ${1:outer ${2:inner}} y", "x outer inner y", 13, (2, 13)),
        (r"cost \$5 \} \\ $TM_SELECTED_TEXT end", r"cost $5 } \  end", 16, None),
        ("${TM_FILENAME:dflt}", "dflt", 4, None),
        ("${TM_FILENAME/(.*)/${1:/upcase}/}x", "x", 1, None),
        ("${1/(.*)/x/}y", "y", 0, None),
        ("$ 5 and ${", "$ 5 and ${", 10, None),
        ("${1:żółw}=$1", "żółw=żółw", 7, (0, 7)),
        (r"${1|a\,b,c|}", "a,b", 3, (0, 3)),
        ("${1:unterminated", "unterminated", 12, (0, 12)),
    ],
)
def test_expand_snippet(snippet: str, text: str, caret: int, selection: Any) -> None:
    sn = expand_snippet(snippet)
    assert (sn.text, sn.caret, sn.selection) == (text, caret, selection)


def test_snippet_variables_and_tabstops() -> None:
    sn = expand_snippet("${TM_SELECTED_TEXT:x}-$TM_LINE_NUMBER-$1-${1}", {"TM_SELECTED_TEXT": "ś"})
    assert sn.text == "ś---" and [t[0] for t in sn.tabstops] == [1, 1]
    assert sn.tabstops[0][1] == b("ś--")


# -- applying ----------------------------------------------------------------------------


def test_completion_edit_fallback_word_prefix() -> None:
    line = "x = zaż"
    it = completion_item_from_lsp({"label": "zażółć"})
    ed = completion_edit(it, line, Pos(0, b(line)))
    assert ed.range == S(0, 4, 0, b(line)) and ed.text == "zażółć" and ed.caret == b("zażółć")
    assert apply_text_edits(line, [{"range": _lsp(ed.range), "newText": ed.text}]) == "x = zażółć"
    # replace mode eats the rest of the word
    line2 = "x = zażend"
    ed = completion_edit(it, line2, Pos(0, b("x = zaż")), mode="replace")
    assert ed.range == S(0, 4, 0, b(line2))


def test_completion_edit_text_edit_extended_while_typing() -> None:
    it = completion_item_from_lsp(
        {
            "label": "print",
            "insertTextFormat": 2,
            "textEdit": {"range": r(0, 0, 0, 2), "newText": "print(${1:obj})"},
            "additionalTextEdits": [{"range": r(0, 0, 0, 0), "newText": "# x\n"}],
        }
    )
    ed = completion_edit(it, "prin", Pos(0, 4))  # user typed 2 more chars after the request
    assert ed.range == S(0, 0, 0, 4)
    assert ed.text == "print(obj)" and ed.selection == (6, 9) and ed.caret == 9
    assert ed.additional_edits[0].new_text == "# x\n"


def test_completion_edit_after_backspace_keeps_the_closing_paren() -> None:
    # print(foo|) asked → range "foo" (6..9); Backspace → print(fo|) → accept "foobar"
    it = completion_item_from_lsp(
        {"label": "foobar", "textEdit": {"range": r(0, 6, 0, 9), "newText": "foobar"}}
    )
    asked = len("print(foo)")
    line = "print(fo)"
    ed = completion_edit(it, line, Pos(0, 8), asked_line_len=asked)
    assert ed.range == S(0, 6, 0, 8)
    new = apply_text_edits(line, [{"range": _lsp(ed.range), "newText": ed.text}])
    assert new == "print(foobar)"  # before: "print(foobar" (the paren was eaten)


def test_completion_edit_follows_typing_and_never_leaves_the_line() -> None:
    it = completion_item_from_lsp(
        {"label": "foobar", "textEdit": {"range": r(0, 6, 0, 9), "newText": "foobar"}}
    )
    asked = len("print(foo)")
    ed = completion_edit(it, "print(foob)", Pos(0, 10), asked_line_len=asked)  # typed "b"
    assert ed.range == S(0, 6, 0, 10)
    # caret moved without typing: the range stays as the server sent it
    assert completion_edit(it, "print(foo)", Pos(0, 7), asked_line_len=asked).range == S(0, 6, 0, 9)
    # three Backspaces past the range's start: never before its start
    assert completion_edit(it, "print)", Pos(0, 6), asked_line_len=asked + 50).range == S(
        0, 6, 0, 6
    )
    # replace mode moves the same way
    it2 = completion_item_from_lsp(
        {
            "label": "foo",
            "textEdit": {"insert": r(0, 0, 0, 2), "replace": r(0, 0, 0, 5), "newText": "foo"},
        }
    )
    ed = completion_edit(it2, "fbar", Pos(0, 1), mode="replace", asked_line_len=5)
    assert ed.range == S(0, 0, 0, 4)


def test_completion_edit_insert_replace_modes() -> None:
    it = completion_item_from_lsp(
        {
            "label": "foo",
            "textEdit": {"insert": r(0, 0, 0, 2), "replace": r(0, 0, 0, 5), "newText": "foo"},
        }
    )
    assert completion_edit(it, "fobar", Pos(0, 2)).range == S(0, 0, 0, 2)
    assert completion_edit(it, "fobar", Pos(0, 2), mode="replace").range == S(0, 0, 0, 5)


def _lsp(s: Span) -> dict[str, Any]:
    return r(s.start.line, s.start.col, s.end.line, s.end.col)
