"""What a plugin page serves (``ui/webview/assets.AssetSite``): the files of the plugin's
``web/`` folder and nothing else, HTML with the CSP and the bridge injected, the bridge with
the page's boot data — no web view needed. In a real web view: ``test_webview_assets.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.ui.test_webview_assets import make_plugin
from untitled3000.ui.webview.assets import BRIDGE_PATH, AssetSite


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    dest = tmp_path / "webdemo"
    make_plugin(dest)
    return dest


def _site(plugin: Path, *, wasm: bool = False) -> AssetSite:
    return AssetSite(
        plugin / "web",
        label="webdemo",
        wasm=wasm,
        boot=lambda: {"data": {"q": "żółw"}, "state": None, "dialog": True},
    )


def test_site_serves_the_web_folder_only(plugin: Path) -> None:
    site = _site(plugin)
    prefix = f"{site.scheme}:" if site.engine == "edge" else f"{site.scheme}://webdemo/"
    got = site.respond(prefix + "lib/util.js")
    assert got is not None and got[1].startswith("text/javascript")
    assert b"export const add" in got[0]
    data = site.respond(prefix + "add.wasm")
    assert data is not None and data[1] == "application/wasm" and data[0][:4] == b"\0asm"
    for bad in ("../secret.txt", "%2e%2e/secret.txt", "..%5Csecret.txt", "missing.js", "lib", ""):
        assert site.respond(prefix + bad) is None, bad
    assert site.respond(prefix + "__u3k/other.js") is None


def test_site_injects_csp_and_bridge_into_html(plugin: Path) -> None:
    site = _site(plugin, wasm=True)
    prefix = f"{site.scheme}:" if site.engine == "edge" else f"{site.scheme}://webdemo/"
    page = site.respond(prefix + "index.html")
    assert page is not None and page[1].startswith("text/html")
    html = page[0].decode("utf-8")
    head = html.index("<head>") + len("<head>")
    assert html[head:].startswith('<meta http-equiv="Content-Security-Policy"')
    assert "'wasm-unsafe-eval'" in html
    assert f'<script src="/{BRIDGE_PATH}?p=1"></script>' in html
    assert html.index(BRIDGE_PATH) < html.index("main.js")  # before the page's scripts
    bridge = site.respond(prefix + BRIDGE_PATH)
    assert bridge is not None and bridge[1].startswith("text/javascript")
    text = bridge[0].decode("utf-8")
    first = text.splitlines()[0]
    assert first.startswith("window.__u3kBoot = ") and first.endswith(";")
    assert json.loads(first[len("window.__u3kBoot = ") : -1])["data"] == {"q": "żółw"}
    assert 'Object.defineProperty(root, "u3k"' in text


def test_site_refuses_symlinks_out_of_the_folder(plugin: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("x", encoding="utf-8")
    link = plugin / "web" / "link.txt"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("no symlinks here")
    site = _site(plugin)
    prefix = f"{site.scheme}:" if site.engine == "edge" else f"{site.scheme}://webdemo/"
    assert site.respond(prefix + "link.txt") is None
