"""``core/plugin_completion.py``: plugins' completion items next to a language server's."""

from __future__ import annotations

import pytest

from untitled3000.core.completion import (
    CompletionFilter,
    CompletionItem,
    CompletionItemKind,
    CompletionList,
    completion_list_from_lsp,
)
from untitled3000.core.plugin_completion import (
    check_trigger_characters,
    merge_completions,
    plugin_completion,
    plugin_completion_edit,
    replace_columns,
)
from untitled3000.core.textpos import Pos, Span


# -- trigger characters ----------------------------------------------------------------------
def test_trigger_characters_keep_order_and_drop_duplicates() -> None:
    assert check_trigger_characters([".", " ", "."]) == (".", " ")
    assert check_trigger_characters(()) == ()


@pytest.mark.parametrize(
    ("value", "error"),
    [
        (".", TypeError),
        ([1], TypeError),
        (["->"], ValueError),
        ([""], ValueError),
        (None, TypeError),
    ],
)
def test_trigger_characters_refuse(value: object, error: type) -> None:
    with pytest.raises(error):
        check_trigger_characters(value)


# -- replace regions -------------------------------------------------------------------------
def test_replace_columns_are_utf8_columns_on_the_caret_line() -> None:
    # line 1 starts at character 10: "  żółw.ta|ble"  (caret after "ta")
    text = "  żółw.table"
    pos = 10 + text.index("ble")
    cols = replace_columns(10 + 2, 10 + len(text), pos=pos, line_start=10, line_text=text)
    assert cols == (2, len("  żółw.ta".encode()), len(text.encode()))


def test_replace_columns_accepts_a_backwards_region() -> None:
    assert replace_columns(5, 3, pos=4, line_start=0, line_text="abcdefg") == (3, 4, 5)


@pytest.mark.parametrize(
    ("begin", "end", "pos"),
    [
        (2, 4, 5),  # ends before the caret
        (6, 8, 5),  # starts after it
        (0, 12, 5),  # runs past the line's end (another line)
        (-1, 5, 5),  # starts before the line
    ],
)
def test_replace_columns_refuse_regions_off_the_caret(begin: int, end: int, pos: int) -> None:
    assert replace_columns(begin, end, pos=pos, line_start=0, line_text="abcdefghij") is None


# -- items -----------------------------------------------------------------------------------
def test_plugin_item_defaults() -> None:
    it = plugin_completion(label="users", source="SQL")
    assert it.kind == CompletionItemKind.TEXT and it.kind_label == "text"
    assert (it.insert_text, it.sort_text, it.filter_text) == ("users", "users", "users")
    assert it.insert_range is None and it.replace_range is None
    assert not it.is_snippet and it.source == "SQL" and it.documentation_text() == ""


def test_plugin_item_fields() -> None:
    it = plugin_completion(
        label="orders",
        kind="class",
        detail="table",
        documentation="**12** rows",
        insert_text='"orders"',
        sort_text="0",
        filter_text="orders_tbl",
        line=3,
        columns=(4, 6, 9),
        source="SQL",
    )
    assert it.kind == CompletionItemKind.CLASS and it.detail == "table"
    assert it.documentation_text() == "12 rows"  # Markdown → plain text
    assert it.insert_range == Span(Pos(3, 4), Pos(3, 6))
    assert it.replace_range == Span(Pos(3, 4), Pos(3, 9))
    assert (it.sort_text, it.filter_text, it.insert_text) == ("0", "orders_tbl", '"orders"')


def test_snippet_kind_means_snippet_syntax() -> None:
    it = plugin_completion(label="sel", kind="snippet", insert_text="SELECT $1 FROM $2", source="p")
    assert it.is_snippet and it.kind_label == "snippet"


def test_empty_insert_text_is_kept() -> None:
    assert plugin_completion(label="x", insert_text="", source="p").insert_text == ""


# -- merging ---------------------------------------------------------------------------------
def _lsp(*labels: str, incomplete: bool = False) -> CompletionList:
    return completion_list_from_lsp(
        {"isIncomplete": incomplete, "items": [{"label": x, "sortText": f"0{x}"} for x in labels]}
    )


def test_merge_keeps_the_server_first_and_numbers_the_rest() -> None:
    a = [plugin_completion(label="users", source="A"), plugin_completion(label="u2", source="A")]
    b = [plugin_completion(label="uid", source="B")]
    out = merge_completions(_lsp("upper", "update", incomplete=True), [a, b])
    assert [it.label for it in out.items] == ["upper", "update", "users", "u2", "uid"]
    assert [it.index for it in out.items] == [0, 1, 2, 3, 4]
    assert out.is_incomplete  # the server's flag
    assert [it.source for it in out.items] == ["", "", "A", "A", "B"]


def test_merge_without_plugins_is_the_server_list() -> None:
    lsp = _lsp("a")
    assert merge_completions(lsp, []) is lsp
    assert merge_completions(lsp, [[], []]) is lsp


def test_merge_drops_a_plugin_item_seen_before() -> None:
    same = plugin_completion(label="upper", source="A")
    other_text = plugin_completion(label="upper", insert_text="upper()", source="A")
    twice = plugin_completion(label="users", source="B")
    out = merge_completions(
        _lsp("upper"), [[same, other_text, plugin_completion(label="users", source="A")], [twice]]
    )
    assert [(it.label, it.insert_text, it.source) for it in out.items] == [
        ("upper", "upper", ""),
        ("upper", "upper()", "A"),
        ("users", "users", "A"),
    ]


def test_merged_items_interleave_by_score_then_sort_text() -> None:
    plugin = [
        plugin_completion(label="user_id", sort_text="00", source="A"),
        plugin_completion(label="zzz", source="A"),
    ]
    out = merge_completions(_lsp("user", "use"), [plugin])
    res = CompletionFilter(out).filter("us", Pos(0, 2))
    labels = [m.item.label for m in res.matches]
    assert set(labels) == {"user", "use", "user_id"}  # "zzz" does not match
    empty = CompletionFilter(out).filter("", Pos(0, 0))
    # nothing typed: sort text alone — "00" before the server's "0use", "0user"
    assert [m.item.label for m in empty.matches] == ["user_id", "use", "user", "zzz"]


# -- accepting -------------------------------------------------------------------------------
def _item(columns: tuple[int, int, int] | None, line: int = 0, **kw: str) -> CompletionItem:
    return plugin_completion(label="users", line=line, columns=columns, source="p", **kw)


def test_edit_replaces_the_word_by_default() -> None:
    edit = plugin_completion_edit(_item(None), "select us", Pos(0, 9))
    assert edit.range == Span(Pos(0, 7), Pos(0, 9)) and edit.text == "users"


def test_edit_replaces_the_whole_region() -> None:
    # "from sch.us|ers_old" — region "us…old" (7..14), asked with the caret at 9
    line = "from sch.users_old"
    edit = plugin_completion_edit(_item((9, 11, 18)), line, Pos(0, 11))
    assert edit.range == Span(Pos(0, 9), Pos(0, 18))


def test_edit_follows_the_caret_when_the_user_typed_on() -> None:
    # asked at "us|ers_old", the user typed "e": "use|ers_old"
    line = "from sch.useers_old"
    edit = plugin_completion_edit(_item((9, 11, 18)), line, Pos(0, 12))
    assert edit.range == Span(Pos(0, 9), Pos(0, 19))


def test_edit_after_a_backspace() -> None:
    # asked at "us|ers_old", the user deleted the "s": "u|ers_old"
    line = "from sch.uers_old"
    edit = plugin_completion_edit(_item((9, 11, 18)), line, Pos(0, 10))
    assert edit.range == Span(Pos(0, 9), Pos(0, 17))


def test_edit_never_runs_past_the_line_or_before_its_start() -> None:
    edit = plugin_completion_edit(_item((9, 11, 18)), "from sch.us", Pos(0, 11))
    assert edit.range == Span(Pos(0, 9), Pos(0, 11))
    edit = plugin_completion_edit(_item((9, 11, 12)), "from sch.users", Pos(0, 5))
    assert edit.range.start == Pos(0, 9) and edit.range.end >= edit.range.start


def test_snippet_edit_selects_the_first_placeholder() -> None:
    item = plugin_completion(
        label="sel", kind="snippet", insert_text="SELECT ${1:cols} FROM $2", source="p"
    )
    edit = plugin_completion_edit(item, "sel", Pos(0, 3))
    assert edit.text == "SELECT cols FROM " and edit.selection == (7, 11)
