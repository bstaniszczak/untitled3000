"""Smoke test of the pure helpers in data/preview/preview.js (needs node; skipped without)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from untitled3000.core.markdown import preview_dir

NODE = shutil.which("node")

SCRIPT = r"""
const p = require(process.argv[1]);
const entries = [
  // a list (lines 5-9) whose items are nested entries, then a paragraph and a code block
  {line: 0, end: 1, top: 0, height: 40},
  {line: 2, end: 4, top: 60, height: 40},
  {line: 5, end: 9, top: 120, height: 90},
  {line: 5, end: 6, top: 120, height: 30},
  {line: 6, end: 9, top: 150, height: 60},
  {line: 10, end: 20, top: 240, height: 200},
];
const out = {
  offsets: [0, 1, 3, 5, 5.5, 7.5, 9.5, 15, 25].map(l => p.offsetForLine(entries, l, 30, 640)),
  lines: [0, 20, 50, 80, 125, 180, 225, 340, 540, 640].map(
    y => p.lineAtOffset(entries, y, 30, 640)),
  roundTrip: [0.5, 2.5, 5.25, 7, 12.5, 19].map(
    l => p.lineAtOffset(entries, p.offsetForLine(entries, l, 30, 640), 30, 640)),
  empty: [p.offsetForLine([], 3, 1, 0), p.lineAtOffset([], 100, 1, 0)],
  strip: p.stripLineAttrs('<p data-line="3" data-line-end="4" class="x">a</p>'),
};
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_preview_js_line_interpolation() -> None:
    assert NODE is not None
    js = preview_dir() / "preview.js"
    r = subprocess.run(
        [NODE, "-e", SCRIPT, str(js)], capture_output=True, text=True, timeout=30, check=False
    )
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    # inside a block: linear within it; between blocks: linear across the gap; after the
    # last block: towards (lineCount, document height); nested: the deepest entry wins
    assert out["offsets"] == pytest.approx([0, 40, 80, 120, 135, 180, 225, 340, 540])
    assert out["lines"] == pytest.approx([0, 0.5, 1.5, 3, 5 + 1 / 6, 7.5, 9.5, 15, 25, 30])
    assert out["roundTrip"] == pytest.approx([0.5, 2.5, 5.25, 7, 12.5, 19])
    assert out["empty"] == [0, 0]
    assert out["strip"] == '<p class="x">a</p>'


POLICY = r"""
const p = require(process.argv[1]);
const base = "file:///C:/repo/docs/";
const values = JSON.parse(process.argv[2]);
console.log(JSON.stringify({
  resource: values.resource.map(v => p.resourceAllowed(v, base)),
  srcset: values.srcset.map(v => p.srcsetAllowed(v, base)),
  style: values.style.map(v => p.cleanStyle(v)),
}));
"""

ALLOWED = ["img/a.png", "../b.png", "/C:/x.png", "file:///D:/x.png", "data:image/png;base64,AA"]
REFUSED = [
    "//host/x.png",
    "\\\\host\\share\\x.png",
    "/\\host/x.png",
    "\\/host/x.png",
    "file://host/share/x.png",
    "file:\\\\host\\x.png",
    "https://e.com/x.png",
    "http://127.0.0.1/x",
    "ftp://h/x",
    " //host/x.png",
    "\t//host/x.png",
]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_preview_js_resource_policy() -> None:
    assert NODE is not None
    js = preview_dir() / "preview.js"
    values = {
        "resource": ALLOWED + REFUSED,
        "srcset": ["a.png 1x, b.png 2x", "a.png 1x, //host/b.png 2x", "https://e.com/a.png"],
        "style": [
            "color: red",
            "background: url(//host/x.png) no-repeat",
            "background-image: URL( 'file://host/s/x' )",
            "background: u\\72l(//host/x)",
            "background: image-set('//host/x' 1x)",
        ],
    }
    r = subprocess.run(
        [NODE, "-e", POLICY, str(js), json.dumps(values)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["resource"] == [True] * len(ALLOWED) + [False] * len(REFUSED)
    assert out["srcset"] == [True, False, False]
    assert out["style"][0] == "color: red"
    for cleaned in out["style"][1:]:
        assert "url(" not in cleaned.lower() and "host" not in cleaned, cleaned
