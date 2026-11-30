"""Serving a plugin's ``web/`` folder to a real web view (WebView2 / WebKitGTK / WKWebView):
the decision of ``spikes/s09_web_assets.py`` checked on every platform (CI runs it on
Windows, Linux under xvfb and macOS). One ``WebPage`` in a plain frame, no editor window.

What must hold everywhere: the page loads from the plugin's own origin, ``window.u3k``
exists before the page's scripts, an ES module imports another, ``fetch`` reads local JSON
and wasm, ``WebAssembly`` compiles only with the manifest's opt-in, the network and files
outside ``web/`` stay out of reach, and ``post`` / ``u3k.post`` round-trip."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import pump, show
from untitled3000.core import webview as rules

pytestmark = pytest.mark.needs_webview

WASM = bytes.fromhex(
    "0061736d0100000001070160027f7f017f030201000707010361646400000a09010700200020016a0b"
)
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<script type="module" src="main.js"></script></head><body>assets</body></html>"""
MAIN = """import { add } from "./lib/util.js";
const report = { kind: "report", module: add(2, 3) === 5, origin: location.origin,
  bridge: typeof u3k === "object", data: u3k.data };
async function run() {
  try { report.json = (await (await fetch("./data.json")).json()).x === 1; }
  catch (e) { report.json = String(e); }
  try {
    const m = await WebAssembly.instantiate(await (await fetch("./add.wasm")).arrayBuffer());
    report.wasm = m.instance.exports.add(2, 2) === 4;
  } catch (e) { report.wasm = "refused"; }
  try { const r = await fetch("../secret.txt"); report.escape = r.ok ? "read" : "refused"; }
  catch (e) { report.escape = "refused"; }
  try { await fetch("https://example.com/"); report.network = "reachable"; }
  catch (e) { report.network = "blocked"; }
  u3k.onMessage((m) => u3k.post({ kind: "echo", m }));
  u3k.post(report);
}
run();
"""


def make_plugin(root: Path) -> Path:
    web = root / "web"
    (web / "lib").mkdir(parents=True)
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    (web / "main.js").write_text(MAIN, encoding="utf-8")
    (web / "lib" / "util.js").write_text("export const add = (a, b) => a + b;", "utf-8")
    (web / "data.json").write_text('{"x": 1}', encoding="utf-8")
    (web / "add.wasm").write_bytes(WASM)
    (root / "secret.txt").write_text("outside web/", encoding="utf-8")
    return web


def _open(wx_app: wx.App, web: Path, *, wasm: bool) -> tuple[wx.Frame, Any, list[Any]]:
    from untitled3000.ui.webview.page import WebPage

    got: list[Any] = []
    frame = wx.Frame(None, title="assets", size=(400, 300))

    def event(msg: rules.PageMessage) -> None:
        if msg.type == "message":
            got.append(msg.data)

    page = WebPage(
        frame,
        root=web,
        entry="index.html",
        label="assets-test",
        boot=lambda: {"data": {"q": "żółw"}, "state": None, "theme": None, "dialog": False},
        on_event=event,
        wasm=wasm,
    )
    sizer = wx.BoxSizer(wx.VERTICAL)
    sizer.Add(page, 1, wx.EXPAND)
    frame.SetSizer(sizer)
    show(frame)
    assert page.ensure_built()
    return frame, page, got


@pytest.mark.parametrize("wasm", [True, False])
def test_plugin_page_modules_fetch_wasm_and_limits(
    wx_app: wx.App, tmp_path: Path, wasm: bool
) -> None:
    frame, page, got = _open(wx_app, make_plugin(tmp_path / "plugin"), wasm=wasm)
    try:
        assert pump(lambda: any(m.get("kind") == "report" for m in got), timeout=20), got
        report = next(m for m in got if m.get("kind") == "report")
        assert report["bridge"] is True
        assert report["data"] == {"q": "żółw"}
        assert report["module"] is True, report
        assert report["origin"] == page.site.origin
        assert report["json"] is True, report
        assert report["wasm"] == (True if wasm else "refused"), report
        assert report["escape"] == "refused"
        assert report["network"] == "blocked"
        assert page.ready
        page.send(json.dumps({"n": 1}))
        assert pump(lambda: {"kind": "echo", "m": {"n": 1}} in got, timeout=10), got
    finally:
        frame.Destroy()
        pump(lambda: False, timeout=0.1)


def test_two_pages_at_once_each_serve_their_own_folder(wx_app: wx.App, tmp_path: Path) -> None:
    """WebKitGTK shares one web context: each page needs its own scheme (``u3k<n>``)."""
    a = _open(wx_app, make_plugin(tmp_path / "a"), wasm=True)
    b = _open(wx_app, make_plugin(tmp_path / "b"), wasm=True)
    try:
        for _frame, _page, got in (a, b):
            assert pump(lambda got=got: any(m.get("kind") == "report" for m in got), timeout=20)
        a[0].Destroy()  # the first one goes; the second keeps working
        pump(lambda: False, timeout=0.2)
        b[1].reload()
        b[2].clear()
        assert pump(lambda: any(m.get("kind") == "report" for m in b[2]), timeout=20)
    finally:
        for frame, _page, _got in (a, b):
            if frame:
                frame.Destroy()
        pump(lambda: False, timeout=0.1)
