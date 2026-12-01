from __future__ import annotations

import textwrap
from typing import Any

from untitled3000.core.markup import (
    markdown_to_text,
    signature_help_text,
    to_plain_text,
    utf16_to_index,
)

PYRIGHT_HOVER = textwrap.dedent(
    """\
    ```python
    (function) def zażółć(a: int, *args: str) -> None
    ```
    ---
    Summary **bold** and *italic*, `snake_case_name` and __dunder__ stays: __init__.


    # Heading
    See [the docs](https://example.com) or <https://x.y>. ![img](a.png)

    > quoted & escaped \\*not emphasis\\* &amp; &lt;tag&gt;&nbsp;x
    * bullet one
    + bullet two
    ~~gone~~ snake_case_and_more
    """
)


def test_markdown_conversion() -> None:
    assert markdown_to_text(PYRIGHT_HOVER) == "\n".join(
        [
            "(function) def zażółć(a: int, *args: str) -> None",
            "",
            "Summary bold and italic, snake_case_name and dunder stays: init.",
            "",
            "Heading",
            "See the docs or https://x.y. img",
            "",
            "quoted & escaped *not emphasis* & <tag> x",
            "- bullet one",
            "- bullet two",
            "gone snake_case_and_more",
        ]
    )


def test_code_block_kept_verbatim() -> None:
    md = "Text\n\n~~~\n  x = **a**  # `y`\n\n\n  y = 1\n~~~\nafter"
    assert markdown_to_text(md) == "Text\n\n  x = **a**  # `y`\n\n  y = 1\nafter"
    # an unterminated fence keeps the rest as code
    assert markdown_to_text("```py\nprint(*a)") == "print(*a)"
    # inline code content is untouched
    assert markdown_to_text("call `__init__(*args)` now") == "call __init__(*args) now"


def test_content_shapes() -> None:
    assert to_plain_text(None) == ""
    assert to_plain_text({"kind": "plaintext", "value": "a **b**\n\n\n\nc"}) == "a **b**\n\nc"
    assert to_plain_text({"kind": "markdown", "value": "a **b**"}) == "a b"
    assert to_plain_text({"language": "python", "value": "def f(**kw): ..."}) == "def f(**kw): ..."
    assert to_plain_text(["*x*", {"language": "c", "value": "int y;"}]) == "x\n\nint y;"
    hover = {"contents": {"kind": "markdown", "value": "\n\n# T\n"}, "range": {}}
    assert to_plain_text(hover) == "T"


def test_wrap_and_truncate() -> None:
    md = "word " * 20 + "\n\n```\n" + "c" * 30 + "\n```\n    indented prose that is long enough"
    out = to_plain_text(md, max_width=20)
    lines = out.split("\n")
    assert all(len(ln) <= 20 for ln in lines)
    assert "c" * 19 + "…" in lines
    assert lines[-1].startswith("    ") and lines[-2].startswith("    ")
    short = to_plain_text("a\nb\nc\nd", max_lines=3)
    assert short == "a\nb\n…"
    assert to_plain_text("a\nb", max_lines=3) == "a\nb"


def test_utf16_to_index() -> None:
    s = "f(😀a, b)"
    assert utf16_to_index(s, 0) == 0
    assert utf16_to_index(s, 2) == 2  # before the emoji
    assert utf16_to_index(s, 4) == 3  # after the emoji (2 units)
    assert utf16_to_index(s, 3) == 3  # inside the pair -> after it
    assert utf16_to_index(s, 99) == len(s)


def sig(label: str, params: list[Any], **kw: Any) -> dict[str, Any]:
    return {"label": label, "parameters": [{"label": p} for p in params], **kw}


def test_signature_with_utf8_offsets() -> None:
    label = "zażółć(😀: int, b: str)"
    # the LSP manager hands over UTF-8 byte offsets into the label
    p0 = label.index("😀: int")
    p1 = label.index("b: str")
    b = lambda i: len(label[:i].encode())  # noqa: E731
    params = [[b(p0), b(p0 + len("😀: int"))], [b(p1), b(p1 + len("b: str"))]]
    help = {"signatures": [sig(label, params)], "activeParameter": 1}
    st = signature_help_text(help)
    assert st is not None
    assert st.highlight_chars is not None
    a, b = st.highlight_chars
    assert label[a:b] == "b: str"
    assert st.highlight is not None
    ba, bb = st.highlight
    assert st.text.encode()[ba:bb].decode() == "b: str"
    help["activeParameter"] = 0
    st = signature_help_text(help)
    assert st is not None and st.highlight_chars is not None
    assert label[slice(*st.highlight_chars)] == "😀: int"


def test_signature_string_labels_and_active_rules() -> None:
    sigs = [
        sig("f(f, x)", ["f", "x"], documentation="First."),
        sig(
            "g(a, b)",
            ["a", "b"],
            activeParameter=1,
            documentation={"kind": "markdown", "value": "**Second**"},
        ),
    ]
    st = signature_help_text({"signatures": sigs})
    assert st is not None
    assert st.active_signature == 0 and st.signature_count == 2
    assert st.highlight_chars == (2, 3)  # the parameter "f", not the function name
    assert st.text == "f(f, x)\nFirst."
    # per-signature activeParameter overrides the top-level one
    st = signature_help_text({"signatures": sigs, "activeSignature": 1, "activeParameter": 0})
    assert st is not None and st.active_parameter == 1 and st.highlight_chars == (5, 6)
    assert st.text == "g(a, b)\nSecond"
    # out of range / null -> no highlight; bad activeSignature -> 0
    st = signature_help_text({"signatures": sigs, "activeSignature": 7, "activeParameter": 5})
    assert st is not None and st.active_signature == 0 and st.highlight is None
    st = signature_help_text({"signatures": sigs, "activeParameter": None})
    assert st is not None and st.highlight is None
    assert signature_help_text(None) is None
    assert signature_help_text({"signatures": []}) is None


def test_signature_param_doc_and_limits() -> None:
    s = sig("h(x)", ["x"], documentation="line1\nline2\nline3")
    s["parameters"][0]["documentation"] = "the x"
    st = signature_help_text({"signatures": [s]}, max_lines=2)
    assert st is not None
    assert st.text == "h(x)\nthe x\n…"
    st = signature_help_text({"signatures": [s]}, documentation=False)
    assert st is not None and st.text == "h(x)" and st.highlight == (2, 3)
    no_params = signature_help_text({"signatures": [{"label": "k()"}]})
    assert no_params is not None and no_params.active_parameter is None


def test_markup_links_on_normal_input_unchanged() -> None:
    assert markdown_to_text("see [docs](http://x.y/z) and ![img](a.png) and [ref][1]") == (
        "see docs and img and ref"
    )


def test_markup_hostile_brackets_finish_quickly() -> None:
    import time

    for hostile in ("[a" * 50_000, "[a](" * 25_000, "![" * 50_000, "[a][" * 25_000):
        start = time.perf_counter()
        markdown_to_text(hostile)
        assert time.perf_counter() - start < 5.0
