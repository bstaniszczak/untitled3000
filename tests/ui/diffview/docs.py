"""``init`` messages for the diff view page (``data/webview/diff``) — the wire form of
docs/dev/diffview.md built from two texts with :mod:`difflib`, independent of
``core/diffdoc.py`` (the page is tested against the spec, not against the model).

``small_init()`` / ``pr_init()`` / ``hunks_only_init()`` are also checked in as JSON under
``fixtures/`` for manual checks (``python -m tests.ui.diffview.docs`` writes them again);
``big_init(n)`` builds an ``n``-line file for the virtualisation / performance tests.
"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).with_name("fixtures")
CONTEXT = 3

STYLES: list[dict[str, Any]] = [
    {"fg": "#d4d4d4", "bold": False, "italic": False, "underline": False},  # 0 default
    {"fg": "#569cd6", "bold": True, "italic": False, "underline": False},  # 1 keyword
    {"fg": "#ce9178", "bold": False, "italic": False, "underline": False},  # 2 string
    {"fg": "#6a9955", "bold": False, "italic": True, "underline": False},  # 3 comment
    {"fg": "#b5cea8", "bold": False, "italic": False, "underline": False},  # 4 number
]
_TOKEN = re.compile(
    r"(?P<c>#.*)|(?P<s>\"[^\"]*\"|'[^']*')|(?P<n>\b\d+\b)"
    r"|(?P<k>\b(?:def|class|return|import|from|if|else|for|in|while|with|as|None|True|False)\b)"
)
_KIND_STYLE = {"c": 3, "s": 2, "n": 4, "k": 1}


def style_runs(text: str) -> list[list[int]]:
    """Runs ``[start, length, style]`` of a toy Python highlighter (UTF-16 = str offsets
    for the BMP texts used here)."""
    runs: list[list[int]] = []
    pos = 0
    for m in _TOKEN.finditer(text):
        if m.start() > pos:
            runs.append([pos, m.start() - pos, 0])
        kind = m.lastgroup or ""
        runs.append([m.start(), m.end() - m.start(), _KIND_STYLE[kind]])
        pos = m.end()
    if pos < len(text):
        runs.append([pos, len(text) - pos, 0])
    return runs


def word_spans(a: str, b: str) -> tuple[list[list[int]], list[list[int]]]:
    """Changed character ranges of a paired removed / added line (no spans when most of
    the line changed, like core/intraline.py)."""
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.4:
        return [], []
    old: list[list[int]] = []
    new: list[list[int]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            old.append([i1, i2 - i1])
        if j2 > j1:
            new.append([j1, j2 - j1])
    return old, new


def build_doc(
    old: list[str], new: list[str], *, styles: bool = True, hunks_only: bool = False
) -> dict[str, Any]:
    """The wire form (``to_wire``) of the whole-file diff of ``old`` → ``new``."""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    groups = list(sm.get_grouped_opcodes(CONTEXT))
    # rows of the whole file: [kind, old, new, hunk, flags, text, runs, words]
    rows: list[list[Any]] = []
    hunks: list[dict[str, Any]] = []
    oi = 0  # next old line index (0-based) not emitted yet
    ni = 0
    for gi, group in enumerate(groups):
        g_o1, g_n1 = group[0][1], group[0][3]
        if g_o1 > oi:
            if hunks_only:
                rows.append(["gap", None, None, None, 0, "", [g_o1 - oi, g_n1 - ni], []])
            else:
                for k in range(g_o1 - oi):
                    rows.append([" ", oi + k + 1, ni + k + 1, None, 0, old[oi + k], [], []])
        first = len(rows)
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for k in range(i2 - i1):
                    rows.append([" ", i1 + k + 1, j1 + k + 1, gi, 0, old[i1 + k], [], []])
                continue
            dels = [["-", i1 + k + 1, None, gi, 0, old[i1 + k], [], []] for k in range(i2 - i1)]
            adds = [["+", None, j1 + k + 1, gi, 0, new[j1 + k], [], []] for k in range(j2 - j1)]
            for d, a in zip(dels, adds, strict=False):
                if d[5].rstrip("\r") == a[5].rstrip("\r") and d[5] != a[5]:
                    d[4] |= 2
                    a[4] |= 2
                    continue
                d[7], a[7] = word_spans(d[5], a[5])
            rows.extend(dels)
            rows.extend(adds)
        last = len(rows) - 1
        o_len = group[-1][2] - g_o1
        n_len = group[-1][4] - g_n1
        hunks.append(
            {
                "first": first,
                "last": last,
                "header": f"@@ -{g_o1 + 1},{o_len} +{g_n1 + 1},{n_len} @@",
                "stage": True,
            }
        )
        oi, ni = group[-1][2], group[-1][4]
    if oi < len(old):
        if hunks_only:
            rows.append(["gap", None, None, None, 0, "", [len(old) - oi, len(new) - ni], []])
        else:
            for k in range(len(old) - oi):
                rows.append([" ", oi + k + 1, ni + k + 1, None, 0, old[oi + k], [], []])
    if styles:
        for row in rows:
            if row[0] != "gap":
                row[6] = style_runs(row[5])
    return {"rows": rows, "hunks": hunks, "split": split_pairs(rows), "complete": not hunks_only}


def split_pairs(rows: list[list[Any]]) -> list[list[int]]:
    out: list[list[int]] = []
    i = 0
    while i < len(rows):
        if rows[i][0] not in ("-", "+"):
            out.append([i, i])
            i += 1
            continue
        dels: list[int] = []
        adds: list[int] = []
        while i < len(rows) and rows[i][0] == "-":
            dels.append(i)
            i += 1
        while i < len(rows) and rows[i][0] == "+":
            adds.append(i)
            i += 1
        for k in range(max(len(dels), len(adds))):
            out.append([dels[k] if k < len(dels) else -1, adds[k] if k < len(adds) else -1])
    return out


def row_of(doc: dict[str, Any], side: str, line: int) -> int:
    col = 1 if side == "old" else 2
    return next(i for i, r in enumerate(doc["rows"]) if r[col] == line)


WORKING_CAPS: dict[str, bool] = {
    "stage": True,
    "unstage": False,
    "discard": True,
    "lines": True,
    "comment": False,
    "commentOutsideHunks": False,
    "rangeAcrossHunks": False,
    "suggest": False,
    "review": False,
    "resolve": False,
    "viewed": False,
    "applySuggestion": False,
    "openInEditor": True,
}
PR_CAPS: dict[str, bool] = {
    "stage": False,
    "unstage": False,
    "discard": False,
    "lines": False,
    "comment": True,
    "commentOutsideHunks": False,
    "rangeAcrossHunks": False,
    "suggest": True,
    "review": True,
    "resolve": True,
    "viewed": True,
    "applySuggestion": True,
    "openInEditor": True,
}


def _init(
    doc: dict[str, Any],
    *,
    path: str,
    caps: dict[str, bool],
    source: dict[str, str],
    threads: list[dict[str, Any]] | None = None,
    orphans: list[dict[str, Any]] | None = None,
    review: dict[str, Any] | None = None,
    viewed: dict[str, Any] | None = None,
    layout: str = "unified",
) -> dict[str, Any]:
    return {
        "op": "init",
        "title": f"DIFF: {path.rsplit('/', 1)[-1]}",
        "source": source,
        "file": {
            "path": path,
            "oldPath": path,
            "status": "M",
            "binary": False,
            "tabSize": 4,
            "language": "python",
        },
        "layout": layout,
        "ignoreWhitespace": False,
        "wordDiff": True,
        "caps": caps,
        "doc": doc,
        "styles": STYLES,
        "threads": threads or [],
        "orphans": orphans or [],
        "review": review,
        "viewed": viewed,
        "keepPosition": False,
    }


def _lines(text: str) -> list[str]:
    """Lines split at LF only (a CR stays in its line: an EOL-only change)."""
    return text.split("\n")


SMALL_OLD = _lines(
    """import os
import sys


def greet(name):
    # say hello
    print("Hello, " + name)
    return None


def add(a, b):
    return a + b


def unused():
    pass


class Counter:
    def __init__(self):
        self.count = 0

    def bump(self, step=1):
        self.count += step
        return self.count


if __name__ == "__main__":
    greet("world")
    print(add(1, 2))"""
)

SMALL_NEW = _lines(
    """import os
import sys
import json


def greet(name, punctuation="!"):
    # say hello
    print("Hello, " + name + punctuation)
    return None


def add(a, b):
    return a + b


class Counter:
    def __init__(self):
        self.count = 0\r

    def bump(self, step=2):
        self.count += step
        return self.count


if __name__ == "__main__":
    greet("world")
    print(add(1, 2))
    print(json.dumps({"ok": True}))"""
)


def small_init() -> dict[str, Any]:
    """Working changes of a small Python file: a few hunks, word spans, a line whose
    ending alone changed, no newline at the end of the old side."""
    doc = build_doc(SMALL_OLD, SMALL_NEW)
    last_old = max(i for i, r in enumerate(doc["rows"]) if r[1] == len(SMALL_OLD))
    doc["rows"][last_old][4] |= 1  # the old file has no newline at the end
    return _init(
        doc,
        path="src/app/greet.py",
        caps=WORKING_CAPS,
        source={"kind": "working", "label": "Working tree", "detail": "index ↔ worktree"},
    )


def _pr_texts() -> tuple[list[str], list[str]]:
    old = [f"value_{i} = {i}  # line {i + 1}" for i in range(120)]
    new = list(old)
    new[9] = "value_9 = 90  # changed"
    new[10:12] = ["value_10 = compute(10)", "value_11 = compute(11)", "extra = True"]
    del new[40:43]
    new.insert(70, "def compute(x):")
    new.insert(71, "    return x * 2")
    new[100] = "value_98 = 'ninety-eight'"
    return old, new


def pr_init() -> dict[str, Any]:
    """A pull request's file: threads (a conversation, a suggestion, a resolved one, an
    outdated one, a pending comment), an orphan, a pending review, Viewed."""
    old, new = _pr_texts()
    doc = build_doc(old, new)
    r10 = row_of(doc, "new", 10)
    r11 = row_of(doc, "new", 11)
    r12 = row_of(doc, "new", 12)
    r_old41 = row_of(doc, "old", 41)
    r72 = row_of(doc, "new", 72)
    r101 = row_of(doc, "new", 101)

    def comment(cid: str, author: str, html: str, **extra: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "id": cid,
            "author": author,
            "time": "2026-11-30T09:30:00Z",
            "edited": False,
            "html": html,
            "body": re.sub(r"<[^>]+>", "", html),
            "pending": False,
            "canEdit": author == "me",
            "canDelete": author == "me",
            "suggestions": [],
        }
        base.update(extra)
        return base

    threads: list[dict[str, Any]] = [
        {
            "id": "T1",
            "row": r12,
            "startRow": r10,
            "side": "new",
            "line": 12,
            "startLine": 10,
            "outdated": False,
            "resolved": False,
            "collapsed": False,
            "canReply": True,
            "canResolve": True,
            "comments": [
                comment(
                    "C1",
                    "alice",
                    '<p>Why <code>compute</code> here? <a href="https://example.com/doc">docs</a></p>',
                ),
                comment("C2", "me", "<p>It keeps the values in one place.</p>", edited=True),
            ],
        },
        {
            "id": "T2",
            "row": r72,
            "startRow": None,
            "side": "new",
            "line": 72,
            "startLine": None,
            "outdated": False,
            "resolved": False,
            "collapsed": False,
            "canReply": True,
            "canResolve": True,
            "comments": [
                comment(
                    "C3",
                    "bob",
                    "<p>Use a shift:</p>",
                    suggestions=[
                        {
                            "index": 0,
                            "old": ["    return x * 2"],
                            "new": ["    return x << 1"],
                            "canApply": True,
                        }
                    ],
                )
            ],
        },
        {
            "id": "T3",
            "row": r_old41,
            "startRow": None,
            "side": "old",
            "line": 41,
            "startLine": None,
            "outdated": False,
            "resolved": True,
            "collapsed": True,
            "canReply": True,
            "canResolve": True,
            "comments": [comment("C4", "carol", "<p>Good riddance.</p>")],
        },
        {
            "id": "T4",
            "row": r101,
            "startRow": None,
            "side": "new",
            "line": 101,
            "startLine": None,
            "outdated": True,
            "resolved": False,
            "collapsed": False,
            "canReply": True,
            "canResolve": False,
            "comments": [comment("C5", "me", "<p>Draft note</p>", pending=True)],
        },
        {
            "id": "T5",
            "row": r11,
            "startRow": None,
            "side": "new",
            "line": 11,
            "startLine": None,
            "outdated": False,
            "resolved": False,
            "collapsed": False,
            "canReply": False,
            "canResolve": False,
            "comments": [
                comment(
                    "C6", "dave", "<p>&lt;script&gt;alert(1)&lt;/script&gt; is shown as text</p>"
                )
            ],
        },
    ]
    orphans: list[dict[str, Any]] = [
        {
            "id": "T9",
            "row": None,
            "startRow": None,
            "side": "new",
            "line": 300,
            "startLine": None,
            "outdated": True,
            "resolved": False,
            "collapsed": False,
            "canReply": True,
            "canResolve": True,
            "excerpt": "@@ -298,3 +298,3 @@\n context\n-old line\n+new line",
            "comments": [
                comment("C9", "erin", "<p>On a version of the file this diff does not show.</p>")
            ],
        }
    ]
    return _init(
        doc,
        path="pkg/values.py",
        caps=PR_CAPS,
        source={"kind": "pr", "label": "#12", "detail": "feature → main"},
        threads=threads,
        orphans=orphans,
        review={
            "pending": True,
            "count": 1,
            "verdicts": ["comment", "approve", "request_changes"],
            "provider": "github",
        },
        viewed={"value": "unviewed", "local": False},
    )


def hunks_only_init() -> dict[str, Any]:
    """The texts are not available: the hunks with gap rows between them."""
    old, new = _pr_texts()
    msg = _init(
        build_doc(old, new, hunks_only=True),
        path="pkg/values.py",
        caps=WORKING_CAPS,
        source={"kind": "commit", "label": "abc1234", "detail": "abc1234^ ↔ abc1234"},
    )
    return msg


def big_init(n: int = 5000, *, layout: str = "unified") -> dict[str, Any]:
    """An ``n``-line file with a changed line every 50 lines and a changed + added line
    every 200 (no syntax runs). Built row by row: :func:`build_doc` (difflib) takes seconds
    for 50 000 lines."""
    rows: list[list[Any]] = []
    changed: list[int] = []  # rows of the changes
    new_no = 0
    for i in range(n):
        text = f"    result_{i} = transform(source[{i}], factor={i % 7})  # step {i}"
        if i % 200 == 40 or i % 50 == 25:
            after = text + "  # touched" if i % 200 == 40 else text.replace("factor=", "factor=2*")
            old_words, new_words = word_spans(text, after)
            changed.extend((len(rows), len(rows) + 1))
            rows.append(["-", i + 1, None, None, 0, text, [], old_words])
            new_no += 1
            rows.append(["+", None, new_no, None, 0, after, [], new_words])
            if i % 200 == 40:
                new_no += 1
                changed.append(len(rows))
                rows.append(["+", None, new_no, None, 0, f"    extra_{i} = None", [], []])
        else:
            new_no += 1
            rows.append([" ", i + 1, new_no, None, 0, text, [], []])
    hunks: list[dict[str, Any]] = []
    k = 0
    while k < len(changed):
        first = max(0, changed[k] - CONTEXT)
        last = changed[k]
        while k < len(changed) and changed[k] <= last + 2 * CONTEXT + 1:
            last = changed[k]
            k += 1
        last = min(len(rows) - 1, last + CONTEXT)
        span = rows[first : last + 1]
        olds = [r[1] for r in span if r[1] is not None]
        news = [r[2] for r in span if r[2] is not None]
        for r in span:
            r[3] = len(hunks)
        header = f"@@ -{olds[0]},{len(olds)} +{news[0]},{len(news)} @@"
        hunks.append({"first": first, "last": last, "header": header, "stage": True})
    doc = {"rows": rows, "hunks": hunks, "split": split_pairs(rows), "complete": True}
    return _init(
        doc,
        path="gen/big.py",
        caps=WORKING_CAPS,
        source={"kind": "working", "label": "Working tree", "detail": ""},
        layout=layout,
    )


FIXTURE_BUILDERS = {
    "small.json": small_init,
    "pr.json": pr_init,
    "hunks_only.json": hunks_only_init,
}


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def dump(msg: dict[str, Any]) -> str:
    return json.dumps(msg, ensure_ascii=False, indent=None, separators=(",", ":")) + "\n"


def main() -> None:
    FIXTURES.mkdir(exist_ok=True)
    for name, build in FIXTURE_BUILDERS.items():
        (FIXTURES / name).write_text(dump(build()), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
