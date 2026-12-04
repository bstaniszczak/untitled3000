"""The diff view page's pure helpers ``data/webview/diff/model.js`` under node (skipped
without node): escaping, code HTML from style runs + word spans (UTF-16 offsets), the
unified / split layout, the chunk height index, navigation, comment ranges, suggestions,
relative times, the syntax style sheet. The page in a real web view:
``test_diff_page.py`` (GUI)."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

import pytest

from tests.ui.diffview.docs import PR_CAPS, small_init
from untitled3000.core.paths import package_data_dir

NODE = shutil.which("node")
MODEL = package_data_dir() / "webview" / "diff" / "model.js"

pytestmark = pytest.mark.skipif(NODE is None, reason="node not found")


def run(script: str, data: Any = None) -> Any:
    """Run ``script`` with ``M`` (model.js) and ``data``; it returns a JSON-able value."""
    assert NODE is not None
    harness = (
        "const M = require(process.argv[1]);\n"
        "const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
        f"const result = (function () {{ {script} }})();\n"
        "process.stdout.write(JSON.stringify(result));\n"
    )
    proc = subprocess.run(
        [NODE, "-e", harness, str(MODEL)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_escaping_and_plain_text() -> None:
    got = run("return [M.esc(`<a href=\"x\">'&'</a>`), M.codeHtml('a < b', [], []), M.esc(null)];")
    assert got == ["&lt;a href=&quot;x&quot;&gt;&#39;&amp;&#39;&lt;/a&gt;", "a &lt; b", ""]


def test_code_html_style_runs_and_word_spans_split_each_other() -> None:
    # "if x <= 10:" — runs: "if" keyword (1), " x <= " default (0), "10" number (4), ":" (0);
    # word span over "<= 1" crosses the run boundary
    got = run(
        "return M.codeHtml('if x <= 10:', [[0, 2, 1], [2, 6, 0], [8, 2, 4], [10, 1, 0]], [[5, 4]]);"
    )
    assert got == (
        '<span class="s1">if</span><span class="s0"> x </span>'
        '<span class="s0 w">&lt;= </span><span class="s4 w">1</span>'
        '<span class="s4">0</span><span class="s0">:</span>'
    )


def test_code_html_offsets_are_utf16_and_bad_runs_are_harmless() -> None:
    # "😀" is two UTF-16 code units: the span [2, 1] is the "x" after it
    got = run(
        "return [M.codeHtml('\\u{1F600}x', [], [[2, 1]]),"
        " M.codeHtml('abc', [[0, 99, '\"><img'], [-5, 2, 1]], []),"
        " M.codeHtml('abc', [[1, 0, 2]], [[9, 3]])];"
    )
    assert got[0] == '\U0001f600<span class="w">x</span>'
    assert got[1] == '<span class="s0">abc</span>'  # a style that is not a number: 0
    assert got[2] == "abc"


def test_code_html_cuts_very_long_lines() -> None:
    got = run("return M.codeHtml('x'.repeat(M.MAX_TEXT + 5), [], []);")
    assert got.startswith("x" * 100)
    assert got.endswith('<span class="cut" title="5 more characters">…</span>')


def test_columns_expand_tabs() -> None:
    assert run(
        "return [M.cols('ab', 4), M.cols('\\tx', 4), M.cols('a\\tb', 8), M.cols(null, 4)];"
    ) == [
        2,
        5,
        9,
        0,
    ]


def test_split_layout_maps_rows_and_lines() -> None:
    doc = small_init()["doc"]
    got = run(
        """
        const L = new M.Layout(data.rows, data.split, 'split');
        const U = new M.Layout(data.rows, data.split, 'unified');
        const lines = [];
        for (let r = 0; r < data.rows.length; r++) {
          lines.push([L.lineOf(r, 'old'), L.lineOf(r, 'new')]);
        }
        const fallback = new M.Layout(data.rows, [], 'split');
        const same = JSON.stringify(fallback.pairs) === JSON.stringify(data.split);
        return {n: L.n, un: U.n, lines, pairs: L.pairs, same,
                uni: [U.rowOf(5, 'old'), U.lineOf(7, null), U.rowsOf(9, 3, 'new')]};
        """,
        doc,
    )
    assert got["n"] == len(doc["split"]) and got["un"] == len(doc["rows"])
    assert got["same"] is True  # the page pairs rows like core/diffdoc.py when split is missing
    assert got["uni"] == [5, 7, [3, 9]]
    for line, (left, right) in enumerate(doc["split"]):
        if left >= 0:
            assert got["lines"][left][0] == line
        if right >= 0:
            assert got["lines"][right][1] == line


def test_split_rows_of_a_line_range_follow_the_side() -> None:
    rows = [
        [" ", 1, 1, 0, 0, "a", [], []],
        ["-", 2, None, 0, 0, "b", [], []],
        ["-", 3, None, 0, 0, "c", [], []],
        ["+", None, 2, 0, 0, "B", [], []],
        [" ", 4, 3, 0, 0, "d", [], []],
    ]
    got = run(
        """
        const L = new M.Layout(data, null, 'split');
        return {pairs: L.pairs, old: L.rowsOf(1, 2, 'old'), neu: L.rowsOf(1, 2, 'new'),
                both: L.rowsOf(1, 2, null), filler: L.rowsOf(2, 2, 'new'),
                text: M.linesText(L, 0, 3, 'new'), oldText: M.linesText(L, 0, 3, 'old')};
        """,
        rows,
    )
    assert got["pairs"] == [[0, 0], [1, 3], [2, -1], [4, 4]]
    assert got["old"] == [1, 2]
    assert got["neu"] == [3, 3]
    assert got["both"] == [1, 3]
    assert got["filler"] == [2, 2]  # nothing on the new side: the other side's row
    assert got["text"] == "a\nB\nd"
    assert got["oldText"] == "a\nb\nc\nd"


def test_row_of_number_finds_lines_and_skips_nulls() -> None:
    doc = small_init()["doc"]
    rows = doc["rows"]
    queries = [("old", r[1]) for r in rows if r[1] is not None] + [
        ("new", r[2]) for r in rows if r[2] is not None
    ]
    got = run(
        "return data.q.map(([s, n]) => M.rowOfNumber(data.rows, s, n))"
        ".concat([M.rowOfNumber(data.rows, 'new', 9999), M.rowOfNumber(data.rows, 'old', 0)]);",
        {"rows": rows, "q": queries},
    )
    expected = [
        next(i for i, r in enumerate(rows) if r[1 if s == "old" else 2] == n) for s, n in queries
    ]
    assert got == [*expected, -1, -1]


def test_heights_index() -> None:
    got = run(
        """
        const h = new M.Heights([100, 50, 200]);
        const a = [h.top(0), h.top(1), h.top(2), h.total(), h.find(0), h.find(99), h.find(100),
                   h.find(149), h.find(150), h.find(10000), h.find(-5)];
        const changed = h.set(1, 70);
        const same = h.set(1, 70);
        return a.concat([changed, same, h.top(2), h.total(), h.find(165)]);
        """
    )
    assert got == [0, 100, 150, 350, 0, 0, 1, 1, 2, 2, 0, True, False, 170, 370, 1]


FIND_ROWS = [
    [" ", 1, 1, 0, 0, "Foo bar foo", [], []],
    ["-", 2, None, 0, 0, "old FOO", [], []],
    ["+", None, 2, 0, 0, "new foofoo", [], []],
    ["gap", None, None, None, 0, "", [5, 5], []],
    [" ", 3, 3, 0, 0, "tail", [], []],
]


def test_find_matches_unified_case_and_rows_without_text() -> None:
    got = run(
        """
        const L = new M.Layout(data, null, 'unified');
        const ci = M.findMatches(L, 'foo', false);
        const cs = M.findMatches(L, 'foo', true);
        return [ci.list, cs.list, M.findMatches(L, '', false).list,
                M.findMatches(L, 'gap', false).list, M.findMatches(L, 'o', false, 3)];
        """,
        FIND_ROWS,
    )
    assert got[0] == [[0, 0, 0, ""], [0, 0, 8, ""], [1, 1, 4, ""], [2, 2, 4, ""], [2, 2, 7, ""]]
    assert got[1] == [[0, 0, 8, ""], [2, 2, 4, ""], [2, 2, 7, ""]]  # case-sensitive; no overlap
    assert got[2] == [] and got[3] == []  # empty query; a gap row holds no text
    assert len(got[4]["list"]) == 3 and got[4]["truncated"] is True


def test_find_matches_split_counts_a_context_row_once() -> None:
    got = run(
        """
        const L = new M.Layout(data, null, 'split');
        return [L.pairs, M.findMatches(L, 'foo', false).list];
        """,
        FIND_ROWS,
    )
    assert got[0] == [[0, 0], [1, 2], [3, 3], [4, 4]]
    assert got[1] == [
        [0, 0, 0, "both"],
        [0, 0, 8, "both"],
        [1, 1, 4, "old"],
        [1, 2, 4, "new"],
        [1, 2, 7, "new"],
    ]


def test_find_matches_fold_case_keeps_utf16_offsets() -> None:
    rows = [[" ", 1, 1, 0, 0, "İx Éx", [], []]]  # "İ" lower-cases to two units
    got = run("return M.findMatches(new M.Layout(data, null, 'unified'), 'x', false).list;", rows)
    assert got == [[0, 0, 1, ""], [0, 0, 4, ""]]


def test_find_matches_final_sigma_and_truncation_and_long_rows() -> None:
    rows = [
        [" ", 1, 1, 0, 0, "ΟΔΟΣ x", [], []],  # upper-case word ending in sigma
        [" ", 2, 2, 0, 0, "a" * 19990 + "needle" + "b" * 6000, [], []],
        [" ", 3, 3, 0, 0, "c" * 20005 + "needle", [], []],  # past the 20000-character cap
        [" ", 4, 4, 0, 0, "q q q", [], []],
    ]
    got = run(
        """
        const L = new M.Layout(data, null, 'unified');
        const f = (q, lim) => M.findMatches(L, q, false, lim);
        return [f('οδοσ').list, f('οδος').list,
                f('needle').list, f('q', 3).truncated, f('q', 3).list.length,
                f('q', 2).truncated, f('q', 2).list.length, f('q', 4).truncated];
        """,
        rows,
    )
    assert got[0] == [[0, 0, 0, ""]] and got[1] == [
        [0, 0, 0, ""]
    ]  # sigma and final sigma are one letter
    assert got[2] == [[1, 1, 19990, ""]]  # the match at 20005 is beyond the cap
    assert got[3:] == [False, 3, True, 2, False]  # exactly the limit is not truncated


def test_match_from_picks_the_first_match_at_or_below_a_line_and_wraps() -> None:
    got = run(
        "const l = [[0], [0], [3], [7]];"
        " return [M.matchFrom(l, 0), M.matchFrom(l, 1), M.matchFrom(l, 3), M.matchFrom(l, 4),"
        " M.matchFrom(l, 8), M.matchFrom([], 2)];"
    )
    assert got == [0, 2, 2, 3, 0, -1]


def test_navigation_targets() -> None:
    rows = [[k, None, None, None, 0, "", [], []] for k in " +- -+  -"]
    got = run(
        "const t = [2, 5, 9];"
        " return [M.changeStarts(data), M.navIndex(t, 2, 1), M.navIndex(t, 2, -1),"
        " M.navIndex(t, 9, 1), M.navIndex(t, -1, 1), M.navIndex(t, 100, -1),"
        " M.sortedUnique([5, -1, 2, 5, 3])];",
        rows,
    )
    assert got == [[1, 4, 8], 1, -1, -1, 0, 2, [2, 3, 5]]


def test_comment_ranges_respect_hunks() -> None:
    rows = [
        [" ", 1, 1, None, 0, "a", [], []],
        [" ", 2, 2, 0, 0, "b", [], []],
        ["+", None, 3, 0, 0, "c", [], []],
        [" ", 3, 4, 0, 0, "d", [], []],
        [" ", 4, 5, None, 0, "e", [], []],
        ["-", 5, None, 1, 0, "f", [], []],
        ["gap", None, None, None, 0, "", [3, 3], []],
    ]
    caps = dict(PR_CAPS)
    got = run(
        """
        const L = new M.Layout(data.rows, null, 'unified');
        const c = data.caps;
        const across = Object.assign({}, c, {rangeAcrossHunks: true, commentOutsideHunks: true});
        const none = Object.assign({}, c, {comment: false});
        return {
          inside: M.commentRange(L, c, 1, 3, null),
          stops: M.commentRange(L, c, 1, 6, null),
          up: M.commentRange(L, c, 3, 0, null),
          outside: M.commentRange(L, c, 0, 2, null),
          across: M.commentRange(L, across, 0, 6, null),
          off: M.commentRange(L, none, 1, 1, null),
          flags: data.rows.map((r) => M.commentable(r, c)),
          suggestion: M.suggestionLines(data.rows, 0, 5),
          nothing: M.suggestionLines(data.rows, 5, 6),
        };
        """,
        {"rows": rows, "caps": caps},
    )
    assert got["inside"] == {"startLine": 1, "endLine": 3, "startRow": 1, "endRow": 3}
    assert got["stops"]["endRow"] == 3  # row 4 is outside every hunk (GitHub)
    assert got["up"] == {"startLine": 1, "endLine": 3, "startRow": 1, "endRow": 3}
    assert got["outside"] is None
    assert got["across"]["endRow"] == 5  # GitLab-like caps: up to the gap row
    assert got["off"] is None
    assert got["flags"] == [False, True, True, True, False, True, False]
    assert got["suggestion"] == ["a", "b", "c", "d", "e"]
    assert got["nothing"] is None


def test_relative_times() -> None:
    now = "Date.parse('2026-12-01T12:00:00Z')"
    got = run(
        f"const now = {now}; return ['2026-12-01T11:59:50Z', '2026-12-01T11:59:00Z',"
        " '2026-12-01T11:30:00Z', '2026-12-01T09:00:00Z', '2026-11-30T09:00:00Z',"
        " '2026-11-20T12:00:00Z', '2026-01-02T12:00:00Z', 'garbage']"
        ".map((t) => M.relTime(t, now));"
    )
    assert got == [
        "just now",
        "a minute ago",
        "30 minutes ago",
        "3 hours ago",
        "yesterday",
        "11 days ago",
        "on 2026-01-02",
        "",
    ]


def test_style_sheet_takes_only_well_formed_colours() -> None:
    styles = [
        {"fg": "#abcdef", "bold": True},
        {"fg": "red;} body{display:none", "bg": "#123"},
        {"fg": "rgb(1, 2, 3)", "italic": True, "underline": True},
        None,
        {},
    ]
    got = run("return M.styleSheet(data);", styles)
    assert got.split("\n") == [
        ".s0{color:#abcdef;font-weight:bold}",
        ".s1{background-color:#123}",
        ".s2{color:rgb(1, 2, 3);font-style:italic;text-decoration:underline}",
    ]
