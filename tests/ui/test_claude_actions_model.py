"""The pure part of the Claude actions (ui/bridge/actions/model.py): the scope at the caret
(selection / symbol / line), placeholders, presets, the prompt history, target choice."""

from __future__ import annotations

from pathlib import Path

from untitled3000.core import jsonc
from untitled3000.core.claude_target import make_target
from untitled3000.core.markdown.outline import markdown_outline
from untitled3000.core.paths import package_data_dir
from untitled3000.core.settings import parse_settings_object
from untitled3000.core.symbols import Symbol, SymbolKind, python_outline
from untitled3000.core.textpos import Pos, Span
from untitled3000.ui.bridge.actions.model import (
    ActionScope,
    PromptHistory,
    fill_template,
    find_preset,
    make_scope,
    parse_presets,
    pick_target,
    relative_display,
    span_lines,
    target_label,
)

SRC = '''class Shape:
    """A shape."""

    def area(self) -> float:
        return 0.0

    def name(self) -> str:
        return "shape"


LIMIT = 3


def report(shapes: list[Shape]) -> str:
    total = sum(s.area() for s in shapes)
    return f"{total}"
'''
LINES = SRC.splitlines()


def _lines(a: int, b: int) -> str:
    return "\n".join(LINES[a : b + 1])


def _scope(caret: Pos, selection: Span | None = None, sel_text: str = "", **kw: object):
    root = Path("/work/proj").absolute()
    args: dict[str, object] = {
        "path": root / "shapes" / "geometry.py",
        "project_root": root,
        "language": "python",
        "symbols": python_outline(SRC),
        "caret": caret,
        "selection": selection,
        "selected_text": sel_text,
        "lines_text": _lines,
    }
    args.update(kw)
    return make_scope(**args)  # pyright: ignore[reportArgumentType]


def test_symbol_at_the_caret_is_the_innermost_block() -> None:
    s = _scope(Pos(4, 10))  # inside area()
    assert (s.source, s.symbol, s.kind) == ("symbol", "Shape.area", "method")
    assert (s.line_start, s.line_end, s.lines) == (3, 4, "4-5")
    assert s.display_path == "shapes/geometry.py"
    assert s.text == _lines(3, 4)
    assert s.target == "the method `Shape.area`"
    assert s.summary == "the method `Shape.area` — shapes/geometry.py:4-5"
    s = _scope(Pos(1, 6))  # the class docstring: the class
    assert (s.symbol, s.kind, s.lines) == ("Shape", "class", "1-8")
    s = _scope(Pos(14, 4))
    assert (s.symbol, s.kind) == ("report", "function")


def test_variables_are_not_a_scope_outside_any_block_the_line() -> None:
    s = _scope(Pos(10, 2))  # LIMIT = 3: a constant, not a block
    assert (s.source, s.symbol, s.kind, s.lines) == ("line", "", "", "11")
    assert s.target == "the code at line 11"
    assert s.text == "LIMIT = 3"
    s = _scope(Pos(8, 0), symbols=[])  # no symbols at all (no server, no outline)
    assert s.source == "line" and s.lines == "9"


def test_selection_wins_and_names_the_symbol_around_it() -> None:
    sel = Span(Pos(14, 4), Pos(15, 10))
    s = _scope(Pos(15, 10), sel, "total = …")
    assert (s.source, s.symbol, s.kind, s.lines) == ("selection", "report", "function", "15-16")
    assert s.text == "total = …"
    assert s.target == "the selected code in the function `report`"
    # whole lines selected (the end is at column 0 of the next line): that line is not in
    s = _scope(Pos(10, 0), Span(Pos(9, 0), Pos(11, 0)), "x")
    assert (s.lines, s.symbol, s.target) == ("10-11", "", "the selected code")
    # spanning two methods: the class around both
    s = _scope(Pos(7, 3), Span(Pos(4, 0), Pos(7, 3)), "x")
    assert (s.symbol, s.kind) == ("Shape", "class")


def test_markdown_sections() -> None:
    md = "# Title\n\nintro\n\n## Install\n\nrun it\n\n## Use\n\nmore\n"
    s = _scope(Pos(6, 2), symbols=markdown_outline(md), language="markdown")
    assert (s.source, s.symbol.split(".")[-1], s.kind) == ("symbol", "Install", "section")


def test_lsp_symbols_are_used_like_the_outline() -> None:
    fn = Symbol(
        "compute",
        int(SymbolKind.FUNCTION),
        Span(Pos(2, 0), Pos(6, 0)),
        Span(Pos(2, 4), Pos(2, 11)),
    )
    s = _scope(Pos(3, 1), symbols=[fn], language="rust")
    assert (s.symbol, s.kind, s.lines, s.language) == ("compute", "function", "3-6", "rust")


def test_span_lines_and_relative_paths() -> None:
    assert span_lines(Span(Pos(3, 2), Pos(3, 2))) == (3, 3)
    assert span_lines(Span(Pos(3, 0), Pos(4, 0))) == (3, 3)
    assert span_lines(Span(Pos(3, 0), Pos(4, 1))) == (3, 4)
    root = Path("/work/proj").absolute()
    assert relative_display(root / "a" / "b.py", root) == "a/b.py"
    other = Path("/elsewhere/c.py").absolute()
    assert relative_display(other, root) == str(other)
    sibling = root.parent / "projx" / "d.py"  # a name starting like the project's
    assert relative_display(sibling, root) == str(sibling)
    assert relative_display(None, root) == "untitled"
    assert relative_display(other, None) == str(other)


def test_fill_template_replaces_known_placeholders_only() -> None:
    s = ActionScope("symbol", None, "g.py", "python", 3, 4, "Shape.area", "method", "code")
    out = fill_template(
        "{target}|{symbol}|{kind}|{path}|{lines}|{language}|{selection}|{other}|{}|{{x}}", s
    )
    assert out == "the method `Shape.area`|Shape.area|method|g.py|4-5|python|code|{other}|{}|{{x}}"


def test_parse_presets_skips_bad_entries() -> None:
    value = [
        {"name": "Explain", "template": "Explain {target}"},
        {"name": " ", "template": "x"},
        {"name": "No template"},
        "junk",
        {"name": "explain", "template": "a duplicate"},
        {"name": "Tests", "template": "  Write tests  "},
    ]
    presets = parse_presets(value)
    assert [(p.name, p.template) for p in presets] == [
        ("Explain", "Explain {target}"),
        ("Tests", "Write tests"),
    ]
    assert parse_presets(None) == [] and parse_presets({"name": "x"}) == []
    assert find_preset(presets, "tests") is presets[1]
    assert find_preset(presets, "nope") is None


def test_default_presets() -> None:
    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    claude = parse_settings_object(jsonc.loads(text)).general["claude"]
    names = [p.name for p in parse_presets(claude["prompt_presets"])]
    assert names == ["Explain this", "Where is it used", "Write tests", "Refactor", "Document"]
    s = ActionScope("symbol", None, "g.py", "python", 3, 4, "Shape.area", "method")
    assert fill_template(claude["ask_template"], s) == (
        "About the method `Shape.area` in g.py (lines 4-5): "
    )


def test_history_walks_like_a_shell() -> None:
    h = PromptHistory(limit=3)
    assert h.older("draft") is None and h.newer() is None
    for t in ("one", "two", " ", "three", "two"):
        h.add(t)
    assert h.items == ["one", "three", "two"]  # repeated → moved to the end, blanks skipped
    assert h.older("typing") == "two"
    assert h.older("two") == "three"
    assert h.older("three") == "one"
    assert h.older("one") is None  # the oldest: stays
    assert h.newer() == "three"
    assert h.newer() == "two"
    assert h.newer() == "typing"  # past the newest: the draft is back
    assert h.newer() is None
    h.add("four")
    assert h.items == ["three", "two", "four"]  # limit


def test_pick_target() -> None:
    root = Path.cwd()
    a, b = make_target(root, "1"), make_target(root, "2")
    assert pick_target([], None) is None
    assert pick_target([a], None) is a
    assert pick_target([a, b], None) is None  # ask
    assert pick_target([a, b], "1") is a
    assert pick_target([a, b], "gone") is None
    assert pick_target([b], "gone") is b
    assert target_label(a) == "Claude Code in terminal 1"
