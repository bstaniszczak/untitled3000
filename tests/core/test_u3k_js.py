"""The page bridge ``data/webview/u3k.js`` under node with a fake ``window`` / ``document``
(needs node; skipped without): the envelope of every message, messages that wait for the
first handler, state, close-once, theme variables, Escape in dialogs and the keys handed
back to the editor. In a real web view: ``tests/ui/test_webview_assets.py``."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

import pytest

from untitled3000.core.paths import package_data_dir

NODE = shutil.which("node")

HARNESS = r"""
const fs = require("fs");
const sent = [];
const listeners = {};
const docListeners = {};
const style = {};
const attrs = {};
global.window = {
  __u3kBoot: JSON.parse(process.argv[2]),
  wx: { postMessage: (text) => sent.push(JSON.parse(text)) },
  addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
};
global.document = {
  documentElement: {
    style: { setProperty: (k, v) => { style[k] = v; }, colorScheme: "" },
    setAttribute: (k, v) => { attrs[k] = v; },
  },
  addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
};
const fire = (type, e) => (listeners[type] || []).forEach((fn) => fn(e));
const key = (code, mods) => {
  const e = Object.assign({ code, defaultPrevented: false, isComposing: false,
    ctrlKey: false, altKey: false, shiftKey: false, metaKey: false,
    getModifierState: () => false }, mods || {});
  e.prevented = false;
  e.preventDefault = () => { e.prevented = true; };
  e.stopPropagation = () => {};
  fire("keydown", e);
  return e.prevented;
};
new Function("window", fs.readFileSync(process.argv[1], "utf8"))(window);
const u3k = window.u3k;
const got = [];
u3k._receive({ n: 1 });           // before any handler: waits
u3k._receive({ n: 2 });
const off = u3k.onMessage((m) => got.push(m));
u3k._receive({ n: 3 });
off();
u3k._receive({ n: 4 });           // no handler again: waits
u3k.post({ a: [1, "ż"] });
u3k.setState({ tab: 2 });
const typed = key("KeyA");
const palette = key("KeyP", { ctrlKey: true, shiftKey: true });
const copy = key("KeyC", { ctrlKey: true });
u3k._capture(true);
const captured = key("KeyX");
u3k._capture(false);
const escape = key("Escape");
u3k.close({ ok: true });
u3k.close("again");
u3k._theme({ name: "L", dark: false, vars: { "--u3k-bg": "#fff" } });
fire("error", { message: "boom", filename: "main.js", lineno: 3 });
console.log(JSON.stringify({
  sent, got, style, attrs, typed, palette, copy, captured, escape,
  data: u3k.data, state: u3k.state, isDialog: u3k.isDialog,
  bootGone: window.__u3kBoot === undefined,
}));
"""


def _run(boot: dict[str, Any]) -> dict[str, Any]:
    assert NODE is not None
    path = package_data_dir() / "webview" / "u3k.js"
    out = subprocess.run(
        [NODE, "-e", HARNESS, str(path), json.dumps(boot)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_bridge_messages_state_theme_and_dialog_close() -> None:
    boot = {
        "data": {"q": 1},
        "state": None,
        "theme": {"name": "D", "dark": True, "vars": {"--u3k-bg": "#000", "--u3k-fg": "#eee"}},
        "dialog": True,
        "editorKeys": ["ctrl+shift+p"],
        "forwardKeys": True,
    }
    r = _run(boot)
    assert r["bootGone"] and r["isDialog"] and r["data"] == {"q": 1}
    assert r["got"] == [{"n": 1}, {"n": 2}, {"n": 3}]
    sent = r["sent"]
    assert all(m["u3k"] == 1 for m in sent)
    kinds = [m["type"] for m in sent]
    assert kinds[0] == "ready"
    assert {"u3k": 1, "type": "message", "data": {"a": [1, "ż"]}} in sent
    assert {"u3k": 1, "type": "state", "data": {"tab": 2}} in sent
    assert r["state"] == {"tab": 2}
    # keys: typing and Ctrl+C stay, a bound editor key goes back, capture forwards all
    assert not r["typed"] and not r["copy"]
    assert r["palette"] and r["captured"]
    assert [m["key"] for m in sent if m["type"] == "key"] == ["ctrl+shift+p", "x"]
    # Escape closes a dialog with null; a later close does nothing
    assert r["escape"]
    assert [m["data"] for m in sent if m["type"] == "close"] == [None]
    # theme: variables on <html>, data-theme
    assert r["style"] == {"--u3k-bg": "#fff", "--u3k-fg": "#eee"}
    assert r["attrs"] == {"data-theme": "light"}
    errors = [m["data"] for m in sent if m["type"] == "error"]
    assert errors == [{"message": "boom", "source": "main.js", "line": 3}]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_bridge_in_a_pane_keeps_escape_and_forwards_nothing_without_the_flag() -> None:
    r = _run({"editorKeys": ["ctrl+shift+p"], "forwardKeys": False})
    assert not r["escape"] and not r["palette"]
    assert r["data"] is None and not r["isDialog"]
    assert [m["data"] for m in r["sent"] if m["type"] == "close"] == [{"ok": True}]
    assert [m["key"] for m in r["sent"] if m["type"] == "key"] == ["x"]  # capture still works


BLOB_HARNESS = r"""
const fs = require("fs");
const sent = [];
global.window = {
  __u3kBoot: {},
  wx: { postMessage: (text) => sent.push(JSON.parse(text)) },
  addEventListener: () => {},
};
global.document = {
  documentElement: { style: { setProperty: () => {}, colorScheme: "" }, setAttribute: () => {} },
  addEventListener: () => {},
};
new Function("window", fs.readFileSync(process.argv[1], "utf8"))(window);
const u3k = window.u3k;
const big = new Uint8Array(2.5 * 1024 * 1024);
for (let i = 0; i < big.length; i++) big[i] = (i * 7) & 255;
(async () => {
  const errors = [];
  for (const [name, data] of [["", big], [5, big], ["x".repeat(257), big], ["bad", "text"]]) {
    try { await u3k.postBlob(name, data); errors.push(null); } catch (e) { errors.push(e.name); }
  }
  await u3k.postBlob("big.bin", big);
  await u3k.postBlob("empty", new ArrayBuffer(0));
  await u3k.postBlob("blob", new Blob(["hello"]));
  console.log(JSON.stringify({ errors, sent: sent.filter((m) => m.type === "blob") }));
})();
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_post_blob_sends_chunks_the_editor_puts_back_together() -> None:
    from untitled3000.core.webview import BLOB_CHUNK_BYTES, BlobAssembler

    assert NODE is not None
    path = package_data_dir() / "webview" / "u3k.js"
    out = subprocess.run(
        [NODE, "-e", BLOB_HARNESS, str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    r = json.loads(out.stdout)
    assert r["errors"] == ["TypeError", "TypeError", "TypeError", "TypeError"]
    chunks = [m["data"] for m in r["sent"]]
    assert all(m["u3k"] == 1 for m in r["sent"])
    big = [c for c in chunks if c["name"] == "big.bin"]
    assert [c["seq"] for c in big] == [0, 1, 2] and {c["count"] for c in big} == {3}
    assembler = BlobAssembler()
    done = [got for c in chunks if (got := assembler.feed(c)) is not None]
    expected = bytes((i * 7) & 255 for i in range(int(2.5 * BLOB_CHUNK_BYTES)))
    assert done == [("big.bin", expected), ("empty", b""), ("blob", b"hello")]
    assert len({c["id"] for c in chunks}) == 3  # one id per blob
