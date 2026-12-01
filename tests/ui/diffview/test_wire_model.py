"""``core/diffdoc.py``'s ``to_wire()`` against what the diff page expects: the wire shape
check of ``test_page_files.py`` (no GUI) and, under node (skipped without it), the page's
own ``model.js`` reading the documents (split pairing, layout, code HTML)."""

from __future__ import annotations

import difflib
import json
import shutil
import subprocess
from typing import Any

import pytest

from tests.ui.diffview.docs import PR_CAPS, STYLES, _init
from tests.ui.diffview.test_page_files import check_doc, check_init
from untitled3000.core.diffdoc import DiffDocument, from_hunks, from_texts
from untitled3000.core.gitdiff import FileDiff, parse_diff
from untitled3000.core.paths import package_data_dir
from untitled3000.core.textoffsets import utf8_runs_to_utf16

NODE = shutil.which("node")
MODEL = package_data_dir() / "webview" / "diff" / "model.js"

OLD = "".join(f"line {i}\n" for i in range(1, 31))


def unified(old: str, new: str) -> FileDiff:
    """A FileDiff from difflib (texts ending with a newline)."""
    body = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), "a/f", "b/f", n=3
    )
    (fd,) = parse_diff(("diff --git a/f b/f\n" + "".join(body)).encode())
    return fd


def styles_of(doc: DiffDocument) -> dict[int, list[tuple[int, int, int]]]:
    """Toy host runs: the first UTF-8 byte of each row as style 1, the rest as style 0."""
    out: dict[int, list[tuple[int, int, int]]] = {}
    for i, r in enumerate(doc.rows):
        if r.kind != "gap" and r.text:
            n = len(r.text.encode())
            first = len(r.text[0].encode())
            out[i] = utf8_runs_to_utf16(r.text, [(0, first, 1), (first, n - first, 0)])
    return out


def documents() -> dict[str, DiffDocument]:
    new = (
        OLD.replace("line 3\n", "line three\n")
        .replace("line 12\n", "line 12\nadded 😀 here\n")
        .replace("line 25\n", "")
    )
    astral_old = "x = '😀😀' + left\nkeep\n"
    astral_new = "x = '😀😀' + right\nkeep\n"
    fd = unified(OLD, new)
    return {
        "whole": from_hunks(OLD, new, fd),
        "hunks_only_mismatch": from_hunks(OLD, new.replace("line 9\n", "nine\n"), fd),
        "hunks_only_missing": from_hunks(None, new, fd),
        "hunks_only_unknown_end": from_hunks(None, None, fd),
        "computed": from_texts(OLD, new),
        "context_gaps": from_texts(OLD, new, context=1),
        "ignore_whitespace": from_texts("a  b\nc\n", "a b\nC\n", ignore_whitespace=True),
        "no_eol_crlf": from_texts("a\r\nb\r\nlast", "a\r\nb\nlast\nmore"),
        "added": from_texts(None, "one\ntwo\n"),
        "deleted": from_texts("one\ntwo\n", None),
        "astral": from_texts(astral_old, astral_new),
        "empty": from_texts("", ""),
    }


@pytest.mark.parametrize("name", sorted(documents()))
def test_to_wire_has_the_page_shape(name: str) -> None:
    doc = documents()[name]
    for word_diff in (True, False):
        wire = doc.to_wire(styles_of(doc), word_diff=word_diff)
        check_doc(wire, len(STYLES))
        msg = _init(
            json.loads(json.dumps(wire)),
            path="src/f.py",
            caps=PR_CAPS,
            source={"kind": "working", "label": "Working tree", "detail": ""},
        )
        check_init(msg)


def test_the_documents_cover_the_wire_features() -> None:
    wires = {k: d.to_wire(styles_of(d)) for k, d in documents().items()}
    rows = [r for w in wires.values() for r in w["rows"]]
    assert any(r[0] == "gap" for r in rows)
    assert any(r[4] & 1 for r in rows) and any(r[4] & 2 for r in rows)
    assert any(r[7] for r in rows) and any(r[6] for r in rows)
    assert wires["astral"]["rows"][0][7] == [[13, 4]]  # "left" after two emoji (UTF-16)
    assert any(h["stage"] for h in wires["whole"]["hunks"])
    assert not any(h["stage"] for h in wires["computed"]["hunks"])


@pytest.mark.skipif(NODE is None, reason="node not found")
def test_model_js_reads_the_documents() -> None:
    assert NODE is not None
    data = {k: d.to_wire(styles_of(d)) for k, d in documents().items()}
    script = """
    const M = require(process.argv[1]);
    const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));
    const out = {};
    for (const [name, doc] of Object.entries(data)) {
      const S = new M.Layout(doc.rows, doc.split, 'split');
      const U = new M.Layout(doc.rows, doc.split, 'unified');
      const lines = doc.rows.map((r, i) => [S.lineOf(i, 'old'), S.lineOf(i, 'new')]);
      const html = doc.rows.map((r) => r[0] === 'gap' ? '' : M.codeHtml(r[5], r[6], r[7]));
      out[name] = {n: S.n, un: U.n, pairs: S.pairs, fallback: M.pairRows(doc.rows),
                   lines, html};
    }
    process.stdout.write(JSON.stringify(out));
    """
    proc = subprocess.run(
        [NODE, "-e", script, str(MODEL)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    got: dict[str, Any] = json.loads(proc.stdout)
    for name, doc in data.items():
        g = got[name]
        assert g["un"] == len(doc["rows"]), name
        if doc["rows"]:
            # the page takes the model's pairing as is, and pairs rows the same way itself
            assert g["pairs"] == doc["split"], name
            assert g["fallback"] == doc["split"], name
            assert g["n"] == len(doc["split"]), name
        for line, (left, right) in enumerate(doc["split"]):
            if left >= 0:
                assert g["lines"][left][0] == line, name
            if right >= 0:
                assert g["lines"][right][1] == line, name
    # word spans with astral characters land on the right characters
    assert '<span class="s0 w">left</span>' in got["astral"]["html"][0]
    assert '<span class="s0 w">right</span>' in got["astral"]["html"][1]
