"""The description walker of ``default_settings.jsonc`` (``core.settings_schema``): the
one parser of the trailing ``// description`` comments, used by the generated settings
reference (``tools/gen_docs.py``) and by ``Settings.schema()`` of the plugin API."""

from __future__ import annotations

from untitled3000.core import jsonc
from untitled3000.core.paths import package_data_dir
from untitled3000.core.settings import flatten, parse_settings_object
from untitled3000.core.settings_schema import DocLine, settings_rows, walk_default_settings

TEXT = """// header comment
{
  // --- appearance ---
  "theme": "dark", // colour theme
  "editor": {
    "font_size": 11, // size in points
    "rulers": [], // columns
    "inline": {"a": 1}, // an object on one line is a value
    // --- files ---
    "assoc": {}, // globs to syntaxes
  },
  "lsp": {
    "servers": { // the language servers
      "py": {
        "command": ["pyls"], // its command line
        "settings": { // its own settings
          "x": 1, // deep
        },
        "nothing": 2,
      },
    },
  },
  "syntax": {
    "python": { "editor": { "tab_size": 4 } },
    "markdown": {
      "editor": { "word_wrap": true }, // skipped
    },
  },
  "after": true, // after the syntax block
}
"""


def test_walker_gives_every_key_line_with_path_comment_section_and_opens() -> None:
    got = walk_default_settings(TEXT)
    assert got == [
        DocLine(("theme",), "colour theme", "appearance", False),
        DocLine(("editor",), "", "appearance", True),
        DocLine(("editor", "font_size"), "size in points", "appearance", False),
        DocLine(("editor", "rulers"), "columns", "appearance", False),
        DocLine(("editor", "inline"), "an object on one line is a value", "appearance", False),
        DocLine(("editor", "assoc"), "globs to syntaxes", "files", False),
        DocLine(("lsp",), "", "files", True),
        DocLine(("lsp", "servers"), "the language servers", "files", True),
        DocLine(("lsp", "servers", "py"), "", "files", True),
        DocLine(("lsp", "servers", "py", "command"), "its command line", "files", False),
        DocLine(("lsp", "servers", "py", "settings"), "its own settings", "files", True),
        DocLine(("lsp", "servers", "py", "settings", "x"), "deep", "files", False),
        DocLine(("lsp", "servers", "py", "nothing"), "", "files", False),
        DocLine(("after",), "after the syntax block", "files", False),
    ]
    assert got[2].key == "editor.font_size"


def test_rows_are_the_value_lines_of_known_keys() -> None:
    values = {
        "theme": "dark",
        "editor.font_size": 11,
        "editor.rulers": [],
        "editor.inline.a": 1,
        "lsp.servers.py.command": ["pyls"],
        "lsp.servers.py.settings.x": 1,
    }
    assert settings_rows(TEXT, values) == [
        ("theme", "colour theme", "appearance"),
        ("editor.font_size", "size in points", "appearance"),
        ("editor.rulers", "columns", "appearance"),
        ("editor.inline", "an object on one line is a value", "appearance"),
        ("lsp.servers.py.command", "its command line", "files"),
        ("lsp.servers.py.settings.x", "deep", "files"),
    ]


def test_every_default_setting_is_a_row_with_a_description() -> None:
    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    values = flatten(parse_settings_object(jsonc.loads(text)).general)
    rows = settings_rows(text, values)
    assert {k for k, _, _ in rows} == set(values)
    assert [k for k, comment, _ in rows if not comment] == []
