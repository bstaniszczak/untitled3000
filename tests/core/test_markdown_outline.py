from untitled3000.core.markdown.outline import markdown_outline
from untitled3000.core.textpos import Pos


def test_headings_nest_by_level_with_utf8_columns() -> None:
    text = "# Tytuł\n\nintro\n\n## Zażółć\n\ntext\n\n### Deep\n\n## Second\n\n# Other\n"
    syms = markdown_outline(text)
    assert [s.name for s in syms] == ["Tytuł", "Other"]
    assert [c.name for c in syms[0].children] == ["Zażółć", "Second"]
    zz = syms[0].children[0]
    assert [c.name for c in zz.children] == ["Deep"]
    assert zz.selection_range.end == Pos(4, len("## Zażółć".encode()))
    assert zz.range.end.line == 9  # up to the line before "## Second"
    assert syms[0].range.end.line == 11


def test_code_blocks_are_not_headings() -> None:
    assert [s.name for s in markdown_outline("```\n# not a heading\n```\n# Real\n")] == ["Real"]
