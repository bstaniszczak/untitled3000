from __future__ import annotations

import pytest

from untitled3000.core import jsonc
from untitled3000.core.jsonc_edit import (
    add_member,
    append_items,
    append_to_list,
    find_values,
    member_at,
    parse,
    remove_member,
    set_member,
)
from untitled3000.core.settings import normalize_tree

USER = """// my settings
{
  // the font
  "editor": {
    "font_size": 11, // small
    "rulers": [80],
  },
  "theme": "untitled-dark"
}
"""


def tree(text: str) -> dict:
    return normalize_tree(jsonc.loads(text))


def test_parse_spans() -> None:
    root = parse(USER)
    assert root is not None and root.kind == "object"
    assert [m.key for m in root.members] == ["editor", "theme"]
    editor = root.members[0].value
    assert USER[editor.members[0].value.start : editor.members[0].value.end] == "11"
    assert root.members[0].comma is not None and root.members[1].comma is None


@pytest.mark.parametrize("text", ["", "  \n", "// only a comment\n"])
def test_parse_empty(text: str) -> None:
    assert parse(text) is None


@pytest.mark.parametrize("bad", ["{", '{"a" 1}', "[1 2]", "{} x", '{"a": tru}', "/* open"])
def test_parse_errors(bad: str) -> None:
    with pytest.raises(jsonc.JsoncError):
        parse(bad)


def test_replace_existing_value_keeps_comments() -> None:
    out = set_member(USER, ["editor", "font_size"], 13, note="ignored for replacements")
    assert '"font_size": 13, // small' in out
    assert "// the font" in out and "// my settings" in out
    assert tree(out)["editor"] == {"font_size": 13, "rulers": [80]}


def test_replace_every_spelling() -> None:
    text = '{\n  "editor": {"tab_size": 2},\n  "editor.tab_size": 3,\n}\n'
    out = set_member(text, ["editor", "tab_size"], 8)
    assert len(find_values(out, ["editor", "tab_size"])) == 2
    assert tree(out)["editor"]["tab_size"] == 8


def test_insert_into_existing_namespace_with_note() -> None:
    out = set_member(USER, ["editor", "word_wrap"], True, note="imported: word_wrap")
    assert '    "word_wrap": true, // imported: word_wrap\n  },' in out
    assert tree(out)["editor"]["word_wrap"] is True


def test_insert_new_namespace_multiline_then_extend_it() -> None:
    out = set_member(USER, ["files", "default_eol"], "\n", note="n1")
    out = set_member(out, ["files", "atomic_save"], False, note="n2")
    # the last member had no trailing comma: one is added, the new member gets none
    assert '"theme": "untitled-dark",\n  "files": {\n' in out
    assert '"default_eol": "\\n", // n1\n    "atomic_save": false, // n2\n  }\n}' in out
    assert tree(out)["files"] == {"default_eol": "\n", "atomic_save": False}


def test_insert_deep_path() -> None:
    out = set_member("{}", ["a", "b", "c"], [1, 2], note="x")
    assert jsonc.loads(out) == {"a": {"b": {"c": [1, 2]}}}
    assert '"c": [1, 2], // x' in out


def test_empty_text_becomes_object() -> None:
    out = set_member("// header only\n", ["theme"], "x")
    assert out.startswith("// header only\n{")
    assert jsonc.loads(out) == {"theme": "x"}


def test_one_line_object_gets_a_line_break_before_its_bracket() -> None:
    out = set_member('{"editor": {"rulers": [1]}}', ["editor", "font_size"], 9, note="n")
    assert jsonc.loads(out) == {"editor": {"rulers": [1], "font_size": 9}}


def test_dotted_top_level_key_is_found() -> None:
    out = set_member('{ "editor.font_size": 10 }', ["editor", "font_size"], 12)
    assert jsonc.loads(out) == {"editor.font_size": 12}


def test_crlf_is_kept() -> None:
    text = USER.replace("\n", "\r\n")
    out = set_member(text, ["editor", "word_wrap"], True, note="n")
    assert "\n" not in out.replace("\r\n", "")
    assert tree(out)["editor"]["word_wrap"] is True


def test_non_object_root_is_refused() -> None:
    with pytest.raises(jsonc.JsoncError):
        set_member("[]", ["a"], 1)


def test_append_items_after_trailing_comment() -> None:
    text = '// keys\n[\n  { "keys": ["a"] }, // first\n]\n'
    out = append_items(text, ['{ "keys": ["b"] }', '{ "keys": ["c"] }'], header="imported")
    assert out == (
        '// keys\n[\n  { "keys": ["a"] }, // first\n  // imported\n'
        '  { "keys": ["b"] },\n  { "keys": ["c"] },\n]\n'
    )
    assert len(jsonc.loads(out)) == 3


def test_append_items_to_empty_list_and_empty_text() -> None:
    template = "// header\n[\n]\n"
    out = append_items(template, ['{ "x": 1 }'], header="h")
    assert jsonc.loads(out) == [{"x": 1}]
    assert "// header" in out and "  // h\n" in out
    assert jsonc.loads(append_items("", ["1", "2"])) == [1, 2]
    assert jsonc.loads(append_items("[]", ["1"])) == [1]
    assert append_items("[1]", []) == "[1]"


def test_append_items_without_trailing_comma() -> None:
    out = append_items("[\n  1\n]", ["2"])
    assert out == "[\n  1,\n  2\n]"


LAUNCH = """// launch
{
  "configurations": [
    {"name": "a"}, // first
  ],
  "inputs": [],
}
"""


def test_append_to_list_keeps_comments_and_returns_the_place() -> None:
    out, at = append_to_list(LAUNCH, ["configurations"], ['{\n  "name": "b",\n}'])
    assert jsonc.loads(out)["configurations"] == [{"name": "a"}, {"name": "b"}]
    assert "// first" in out and out.startswith("// launch")
    assert out[at:].startswith('{\n      "name": "b"')  # indented like its sibling
    empty, at = append_to_list('{"configurations": []}', ["configurations"], ["1"])
    assert jsonc.loads(empty) == {"configurations": [1]} and empty[at] == "1"
    with pytest.raises(jsonc.JsoncError):
        append_to_list('{"inputs": []}', ["configurations"], ["1"])
    assert append_to_list(LAUNCH, ["configurations"], []) == (LAUNCH, len(LAUNCH))


def test_member_at() -> None:
    assert USER[member_at(USER, "theme") or 0 :].startswith('"theme"')
    assert member_at(USER, "nothing") is None
    assert member_at('{"a": 1, "a": 2}', "a") == 9  # the last one wins, as in the parsers
    assert member_at("// only a comment\n", "a") is None
    for bad in ('{"a": }', "[1]"):
        with pytest.raises(jsonc.JsoncError):
            member_at(bad, "a")


def test_add_member_keeps_the_file_and_takes_its_indentation() -> None:
    text = '// mine\n{\n    "a": 1 // one\n    // tail\n}\n'
    out, at = add_member(text, "b", '{\n  // note\n  "c": [1],\n}')
    assert out == (
        '// mine\n{\n    "a": 1, // one\n    "b": {\n        // note\n        "c": [1],\n'
        "    }\n    // tail\n}\n"
    )
    assert out[at:].startswith('"b": {')
    assert jsonc.loads(out) == {"a": 1, "b": {"c": [1]}}


def test_add_member_replaces_its_commented_out_example() -> None:
    text = '{\n  "a": 1,\n  // "b": {"x": 1}, // what b does\n  // "c": 2,\n}\n'
    out, at = add_member(text, "b", '{\n  "x": 2,\n}')
    assert out == '{\n  "a": 1,\n  "b": {\n    "x": 2,\n  },\n  // "c": 2,\n}\n'
    assert out[at:].startswith('"b"')
    # before a member: a comma after it; a member before it without one gets one
    out, at = add_member('{\n  "a": 1,\n  // "b": 0\n  "c": 3\n}', "b", "2")
    assert out == '{\n  "a": 1,\n  "b": 2,\n  "c": 3\n}'
    assert out[at:].startswith('"b": 2,')
    out, at = add_member('{\n  "a": 1\n  // "b": 0\n}', "b", "2")
    assert out == '{\n  "a": 1,\n  "b": 2\n}' and out[at:].startswith('"b": 2')
    # between a value and its comma: at the end instead
    out, at = add_member('{\n  "a": 1\n  // "b": 0\n  , "c": 3\n}', "b", "2")
    assert jsonc.loads(out) == {"a": 1, "b": 2, "c": 3} and out[at:].startswith('"b": 2')
    # a comment inside another value is not the example
    out, _ = add_member('{\n  "s": {\n    // "b": 1\n  }\n}', "b", "2")
    assert jsonc.loads(out) == {"s": {}, "b": 2} and '    // "b": 1' in out


def test_add_member_crlf_empty_and_one_line() -> None:
    out, at = add_member('{\r\n  "a": 1,\r\n}\r\n', "b", '{\n  "c": 1\n}')
    assert out == '{\r\n  "a": 1,\r\n  "b": {\r\n    "c": 1\r\n  },\r\n}\r\n'
    assert out[at:].startswith('"b"')
    out, at = add_member("", "b", "1")
    assert jsonc.loads(out) == {"b": 1} and out[at:].startswith('"b": 1')
    out, at = add_member('{"a": 1}', "b", "2")
    assert jsonc.loads(out) == {"a": 1, "b": 2} and out[at:].startswith('"b": 2')
    with pytest.raises(jsonc.JsoncError):
        add_member("[]", "b", "1")


# -- remove_member / within / pretty (plugin settings, API 1.3) -------------------------------
def test_remove_member_every_spelling_keeps_the_rest() -> None:
    text = '{\n  "a.b": 1, // one\n  "a": {\n    "b": 2,\n    "c": 3\n  },\n  "d": 4\n}\n'
    out = remove_member(text, ["a", "b"])
    assert out == '{\n  "a": {\n    "c": 3\n  },\n  "d": 4\n}\n'
    assert remove_member(text, ["x"]) == text
    assert remove_member("", ["x"]) == ""


def test_remove_member_one_line_and_crlf() -> None:
    assert jsonc.loads(remove_member('{"a": 1, "b": 2}', ["a"])) == {"b": 2}
    assert jsonc.loads(remove_member('{"a": 1, "b": 2}', ["b"])) == {"a": 1}
    out = remove_member('{\r\n  "a": 1,\r\n  "b": 2\r\n}\r\n', ["a"])
    assert out == '{\r\n  "b": 2\r\n}\r\n'
    with pytest.raises(jsonc.JsoncError):
        remove_member("[1]", ["a"])


def test_within_an_object_its_dotted_keys_count() -> None:
    text = '{\n  "settings": {\n    "p.k": 1\n  },\n  "p": {"k": 9}\n}\n'
    out = set_member(text, ["p", "k"], 2, within=["settings"])
    assert jsonc.loads(out) == {"settings": {"p.k": 2}, "p": {"k": 9}}
    out = remove_member(text, ["p", "k"], within=["settings"])
    assert jsonc.loads(out) == {"settings": {}, "p": {"k": 9}}
    created = set_member('{\n  "exclude": []\n}\n', ["p", "k"], 1, within=["settings"])
    assert jsonc.loads(created) == {"exclude": [], "settings": {"p": {"k": 1}}}
    with pytest.raises(jsonc.JsoncError):
        set_member('{"settings": 3}', ["p", "k"], 1, within=["settings"])


def test_pretty_long_values_take_the_file_indentation() -> None:
    long = [{"name": f"connection-{i}", "host": "db.example.com"} for i in range(3)]
    out = set_member('{\n    "a": 1\n}\n', ["p", "list"], long, pretty=True)
    assert jsonc.loads(out)["p"]["list"] == long
    assert '\n            {\n                "name": "connection-0",' in out
    again = set_member(out, ["p", "list"], long[:2], pretty=True)
    assert jsonc.loads(again)["p"]["list"] == long[:2]
    short = set_member('{\n  "a": 1\n}\n', ["a"], [1, 2], pretty=True)
    assert short == '{\n  "a": [1, 2]\n}\n'
