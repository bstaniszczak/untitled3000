"""Spike 9: serving a plugin's web folder to a WebView — ES modules, fetch, wasm, CSP.

Question: can a ``wx.html2.WebViewHandler`` (custom scheme, ``GetFile`` → ``wx.FSFile``)
serve a page that imports ES modules and fetches local JSON / wasm, with a strict CSP and
no network? (WebView2 refuses module scripts from ``file://``.)

Run: uv run python spikes/s09_web_assets.py   (one window, closes itself after ~5 s)

Prints the URIs the handler sees, the page's origin, and one line per check.

Result (Windows 11, WebView2, wxPython 4.3.2 / wxWidgets 3.3.4; two-step creation with the
handler registered before ``Create``): the page loads from ``https://spike.u3k/`` (the
handler's virtual host), the handler gets ``u3k:<path>`` URIs; an ES module importing
another works (the JavaScript MIME type comes from ``FSFile``), ``fetch`` of JSON and wasm
works with ``connect-src 'self'``; ``WebAssembly.instantiate`` is refused without
``'wasm-unsafe-eval'`` and works with it; ``fetch("https://…")`` is blocked (connect-src);
``../secret.txt`` and ``%2e%2e/secret.txt`` arrive normalised as ``u3k:secret.txt`` (outside
``web/``: refused, the page sees status 500). First page ~700 ms including the WebView2
start, the second page 44 ms. Linux / macOS: ``tests/ui/test_webview_assets.py`` (CI).
"""

from __future__ import annotations

import io
import json
import mimetypes
import os
import sys
import tempfile
import time
from pathlib import Path

import wx
import wx.html2 as html2

# (module) wasm: (func (export "add") (param i32 i32) (result i32) local.get 0 local.get 1 i32.add)
WASM = bytes.fromhex(
    "0061736d0100000001070160027f7f017f030201000707010361646400000a09010700200020016a0b"
)
CSP = (
    "default-src 'self'; script-src 'self'{wasm}; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'self'; form-action 'none'; "
    "object-src 'none'; frame-src 'none'"
)
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<script src="boot.js"></script>
<script type="module" src="main.js"></script></head>
<body style="background:#222;color:#ddd">spike</body></html>"""
BOOT = "window.__boot = performance.now();"
MAIN = """import { add } from "./lib/util.js";
const post = (m) => window.wx.postMessage(JSON.stringify(m));
post({check: "module", ok: add(2, 3) === 5, origin: location.origin, href: location.href});
async function run() {
  try { const j = await (await fetch("./data.json")).json(); post({check: "json", ok: j.x === 1}); }
  catch (e) { post({check: "json", ok: false, err: String(e)}); }
  try {
    const buf = await (await fetch("./add.wasm")).arrayBuffer();
    const m = await WebAssembly.instantiate(buf);
    post({check: "wasm", ok: m.instance.exports.add(2, 2) === 4});
  } catch (e) { post({check: "wasm", ok: false, err: String(e)}); }
  try { const r = await fetch("../secret.txt"); post({check: "escape", status: r.status, ok: !r.ok}); }
  catch (e) { post({check: "escape", ok: true, err: String(e)}); }
  try { const r = await fetch("%2e%2e/secret.txt"); post({check: "escape_enc", status: r.status, ok: !r.ok}); }
  catch (e) { post({check: "escape_enc", ok: true, err: String(e)}); }
  try { await fetch("https://example.com/"); post({check: "network", ok: false}); }
  catch (e) { post({check: "network", ok: true, err: String(e)}); }
  post({check: "done", ms: performance.now()});
}
document.addEventListener("securitypolicyviolation", (e) =>
  post({check: "csp", directive: e.violatedDirective, blocked: e.blockedURI}));
run();
"""


def make_plugin(root: Path) -> Path:
    web = root / "web"
    (web / "lib").mkdir(parents=True)
    (web / "index.html").write_text(PAGE.format(csp=CSP.format(wasm="")), encoding="utf-8")
    wasm_csp = CSP.format(wasm=" 'wasm-unsafe-eval'")
    (web / "wasm.html").write_text(PAGE.format(csp=wasm_csp), encoding="utf-8")
    (web / "boot.js").write_text(BOOT, encoding="utf-8")
    (web / "main.js").write_text(MAIN, encoding="utf-8")
    (web / "lib" / "util.js").write_text("export const add = (a, b) => a + b;", encoding="utf-8")
    (web / "data.json").write_text('{"x": 1}', encoding="utf-8")
    (web / "add.wasm").write_bytes(WASM)
    (root / "secret.txt").write_text("outside the web folder", encoding="utf-8")
    return web


class Handler(html2.WebViewHandler):
    def __init__(self, scheme: str, web: Path) -> None:
        super().__init__(scheme)
        self.web = web
        self.uris: list[str] = []

    def GetFile(self, uri: str):  # noqa: N802 (wx override)
        self.uris.append(uri)
        path = uri.split("://", 1)[-1].split("/", 1)[-1] if "://" in uri else uri.split(":", 1)[1]
        path = path.split("?")[0].split("#")[0].lstrip("/")
        target = (self.web / path).resolve()
        if not target.is_relative_to(self.web.resolve()) or not target.is_file():
            return None
        mime = {".js": "text/javascript", ".wasm": "application/wasm"}.get(target.suffix)
        mime = mime or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        stream = io.BytesIO(target.read_bytes())
        return wx.FSFile(stream, uri, mime, "", wx.DateTime.Now())


class Frame(wx.Frame):
    def __init__(self, web: Path) -> None:
        super().__init__(None, title="spike s09", size=(500, 300))
        backend = html2.WebViewBackendEdge if wx.Platform == "__WXMSW__" else html2.WebViewBackendDefault
        self.t0 = time.perf_counter()
        self.web = html2.WebView.New(backend)  # two-step: handlers before Create (macOS)
        self.handler = Handler("u3k", web)
        if wx.Platform == "__WXMSW__":
            self.handler.SetVirtualHost("spike.u3k")
        self.web.RegisterHandler(self.handler)
        self.web.Create(self)
        print("created in", round((time.perf_counter() - self.t0) * 1000), "ms", flush=True)
        self.web.AddScriptMessageHandler("wx")
        self.web.Bind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, self.on_msg)
        self.pages = ["index.html", "wasm.html"]
        self.load_next()
        wx.CallLater(8000, self.Close)

    def url(self, page: str) -> str:
        if wx.Platform == "__WXMSW__":
            return f"https://spike.u3k/{page}"
        return f"u3k://spike/{page}"

    def load_next(self) -> None:
        page = self.pages.pop(0)
        print(f"--- {page}", flush=True)
        self.t0 = time.perf_counter()
        self.web.LoadURL(self.url(page))

    def on_msg(self, evt: html2.WebViewEvent) -> None:
        msg = json.loads(evt.GetString())
        print(" ", msg, flush=True)
        if msg.get("check") == "done":
            print("  page done in", round((time.perf_counter() - self.t0) * 1000), "ms")
            print("  handler saw:", self.handler.uris, flush=True)
            self.handler.uris = []
            if self.pages:
                wx.CallAfter(self.load_next)
            else:
                wx.CallLater(300, self.Close)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")  # pyright: ignore[reportAttributeAccessIssue]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        web = make_plugin(Path(tmp) / "plugin")
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(Path(tmp) / "webview2")
        app = wx.App(False)
        Frame(web).Show()
        app.MainLoop()


if __name__ == "__main__":
    main()
