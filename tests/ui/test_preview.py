"""Markdown preview inside Markdown tabs, in a real web view (WebView2 / WebKitGTK /
WKWebView; skipped without one)."""

from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

import pytest
import wx

from tests.ui.conftest import pump

pytestmark = pytest.mark.needs_webview

_TEST_RESULT = "u3k_test_result"  # a message type of the tests only (the preview ignores it)
_ids = itertools.count(1)


def _js(preview, expr: str, timeout: float = 5.0) -> str:
    """``String(expr)`` evaluated in the page, as the page reports it.

    Through the page's own message channel, as the app talks to it: the script runs via
    ``MarkdownPreview.run_script`` and posts the value with ``window.wx.postMessage``; the
    reply arrives as EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED. Not ``RunScriptAsync`` + its
    result event: wx wraps that script in ``eval()``, which the page's CSP refuses in
    WebKitGTK and WKWebView ("EvalError: Refused to evaluate a string as JavaScript").
    Asynchronous either way: a synchronous RunScript inside a secondary event loop never
    returns."""
    import wx.html2 as html2

    call = next(_ids)
    box: list[str] = []

    def got(evt) -> None:
        evt.Skip()  # the preview's own handler sees every message too
        try:
            msg = json.loads(evt.GetString())
        except ValueError, TypeError:
            return
        if isinstance(msg, dict) and msg.get("type") == _TEST_RESULT and msg.get("id") == call:
            box.append(str(msg.get("value")))

    script = (
        "(function () { var v;"
        f" try {{ v = String({expr}); }} catch (e) {{ v = 'error: ' + e; }}"
        " window.wx.postMessage(JSON.stringify("
        f"{{type: {json.dumps(_TEST_RESULT)}, id: {call}, value: v}}));"
        " })();"
    )
    web = preview.web
    web.Bind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, got)
    try:
        preview.run_script(script)
        assert pump(lambda: bool(box), timeout=timeout), expr
    finally:
        web.Unbind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, handler=got)
    return box[0]


def _wait_js(preview, script: str, pred, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred(_js(preview, script)):
            return True
        pump(lambda: False, timeout=0.1)
    return False


def _num(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return float("nan")


def _text(preview) -> str:
    return _js(preview, "document.body.innerText")


def _open(frame, path: Path):
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    return frame.find_view(path.resolve())


def test_side_by_side_setting_opens_markdown_split(u3k, tmp_path: Path) -> None:
    """markdown.preview.layout "side_by_side": a Markdown file opens with its preview next to
    the editor (the bar alone went to its split state, the preview was missing)."""
    app = u3k.app
    app.paths.user_settings.write_text(
        '{"markdown": {"preview": {"layout": "side_by_side"}}}', encoding="utf-8"
    )
    app.load_settings()
    p = tmp_path / "sbs.md"
    p.write_text("# Side by side\n\nText.\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert pump(lambda: page.md_bar is not None and page.splitter.IsSplit(), timeout=10.0)
    preview = page.preview
    assert preview is not None and preview.IsShown() and view.IsShown()
    assert page.current_layout() == "split"
    assert pump(lambda: preview.ready, timeout=15.0)


def test_markdown_tab_switches_edit_preview_and_side_by_side(u3k, tmp_path: Path) -> None:
    p = tmp_path / "doc.md"
    body = "".join(f"Paragraph {i} zażółć.\n\n" for i in range(200))
    p.write_text("# Tytuł\n\n" + body, encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert page.md_bar is not None and page.md_bar.IsShown()
    assert page.preview is None  # no WebView until the preview is shown
    assert page.md_bar.tabs.selected == "edit"
    view.SetFocus()
    assert u3k.run_command("markdown.toggle_preview")  # Edit → Preview
    assert page.md_bar.tabs.selected == "preview"
    preview = page.preview
    assert preview is not None and preview.IsShown() and not view.IsShown()
    assert pump(lambda: preview.ready, timeout=15.0)
    assert _wait_js(preview, "document.body.innerText", lambda t: "Tytuł" in t)
    # edits made in the editor show up
    page.show_markdown("edit")
    assert view.IsShown() and not preview.IsShown()
    view.GotoPos(0)
    view.AddText("# Nowy nagłówek\n\n")
    page.show_markdown("preview")
    assert _wait_js(preview, "document.body.innerText", lambda t: "Nowy nagłówek" in t)
    # side by side: both visible, scrolling together
    page.toggle_markdown_layout()
    assert page.splitter.IsSplit() and view.IsShown() and preview.IsShown()
    assert not page.md_bar.tabs.IsShown()
    view.SetFirstVisibleLine(300)
    preview.sync_scroll()
    assert _wait_js(preview, "String(U3K.lineAtTop())", lambda t: _num(t) > 100, 5.0)
    # Ctrl+K, Ctrl+V in side by side → back to the editor alone
    page.toggle_markdown()
    assert not page.splitter.IsSplit() and view.IsShown() and not preview.IsShown()


def test_non_markdown_tab_has_no_bar(u3k, tmp_path: Path) -> None:
    p = tmp_path / "a.py"
    p.write_text("x = 1\n")
    view = _open(u3k, p)
    assert view.page.md_bar is None
    u3k.run_command("markdown.toggle_preview")
    assert view.page.preview is None


def test_links_open_other_pages_in_preview_and_external_in_browser(u3k, tmp_path: Path) -> None:
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("# Strona A\n\n[do B](b.md#sekcja)\n", encoding="utf-8")
    b.write_text("# Strona B\n\n## Sekcja\n\ntext\n", encoding="utf-8")
    u3k.open_markdown(a, preview=True)
    assert pump(lambda: u3k.find_view(a.resolve()) is not None)
    page_a = u3k.find_view(a.resolve()).page
    assert pump(lambda: page_a.preview is not None and page_a.preview.ready, timeout=15.0)
    assert _wait_js(page_a.preview, "document.body.innerText", lambda t: "Strona A" in t)
    page_a.preview._link(b.as_uri() + "#sekcja", "b.md#sekcja")  # what a click posts
    assert pump(lambda: u3k.find_view(b.resolve()) is not None)
    page_b = u3k.find_view(b.resolve()).page
    assert page_b.md_shown == "preview"
    assert pump(lambda: page_b.preview is not None and page_b.preview.ready, timeout=15.0)
    assert _wait_js(page_b.preview, "document.body.innerText", lambda t: "Strona B" in t)
    opened: list[str] = []
    orig = wx.LaunchDefaultBrowser
    wx.LaunchDefaultBrowser = lambda url, *a: opened.append(url) or True  # type: ignore[assignment]
    try:
        page_b.preview._link("https://example.com/x", "https://example.com/x")
    finally:
        wx.LaunchDefaultBrowser = orig
    assert opened == ["https://example.com/x"]


def test_link_clicked_side_by_side_opens_side_by_side(u3k, tmp_path: Path) -> None:
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("# A\n\n[B](b.md)\n", encoding="utf-8")
    b.write_text("# B\n", encoding="utf-8")
    view = _open(u3k, a)
    view.page.show_markdown("edit", layout="split")
    assert pump(lambda: view.page.preview.ready, timeout=15.0)
    view.page.preview._link(b.as_uri(), "b.md")
    assert pump(lambda: u3k.find_view(b.resolve()) is not None)
    page_b = u3k.find_view(b.resolve()).page
    assert pump(lambda: page_b.splitter.IsSplit())
    assert page_b.current_layout() == "split"


def test_directory_links_open_only_real_folders(
    u3k, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A trailing slash only claims a folder: a file behind it is never handed to the system
    (it opens in the editor); a folder or file on another computer asks first."""
    from untitled3000.ui import preview as preview_mod

    repo = tmp_path / "repo"
    (repo / "docs" / "sub").mkdir(parents=True)
    (repo / "docs" / "setup.exe").write_bytes(b"MZ\x00\x00" * 64)
    (repo / "notes.txt").write_text("hello\n", encoding="utf-8")
    readme = repo / "README.md"
    readme.write_text("# R\n", encoding="utf-8")
    u3k.open_markdown(readme, preview=True)
    assert pump(lambda: u3k.find_view(readme.resolve()) is not None)
    page = u3k.find_view(readme.resolve()).page
    assert pump(lambda: page.preview is not None)
    preview = page.preview
    launched: list[Path] = []
    asked: list[tuple[str, str]] = []
    errors: list[str] = []
    touched: list[Path] = []  # what reached the editor (open_file / open_markdown)
    open_file, open_markdown = u3k.open_file, u3k.open_markdown

    def spy_file(path: Path, *a, **kw) -> None:
        touched.append(path)
        open_file(path, *a, **kw)

    def spy_markdown(path: Path, *a, **kw) -> None:
        touched.append(path)
        open_markdown(path, *a, **kw)

    monkeypatch.setattr(preview_mod, "open_folder", launched.append)
    monkeypatch.setattr(
        preview_mod,
        "confirm_network_target",
        lambda _parent, p, what: asked.append((str(p).replace("\\", "/"), what)) or False,
    )
    monkeypatch.setattr(u3k, "show_error", errors.append)
    monkeypatch.setattr(u3k, "open_file", spy_file)
    monkeypatch.setattr(u3k, "open_markdown", spy_markdown)

    preview._link((repo / "docs" / "setup.exe").as_uri() + "/", "docs/setup.exe/")
    assert pump(lambda: bool(errors))  # the editor refuses the binary; nothing runs
    assert "binary" in errors[0]
    touched.clear()
    preview._link("file://evil/share/x.hta/", "file://evil/share/x.hta/")
    preview._link("file://evil/share/run.bat/", "//evil/share/run.bat/")
    # files on another computer ask too, before anything reads (or stats) them
    preview._link("file://evil/share/notes.txt", "//evil/share/notes.txt")
    preview._link("file://evil/share/guide.md", "file://evil/share/guide.md")
    assert asked == [
        ("//evil/share/x.hta", "folder"),
        ("//evil/share/run.bat", "folder"),
        ("//evil/share/notes.txt", "file"),
        ("//evil/share/guide.md", "file"),
    ]
    pump(lambda: False, timeout=0.3)  # nothing may follow a refusal
    assert touched == [] and launched == []
    preview._link((repo / "notes.txt").as_uri() + "/", "notes.txt/")
    assert pump(lambda: u3k.find_view((repo / "notes.txt").resolve()) is not None)
    preview._link((repo / "docs" / "sub").as_uri() + "/", "docs/sub/")
    assert pump(lambda: bool(launched))
    assert [p.resolve() for p in launched] == [(repo / "docs" / "sub").resolve()]
    preview._link("..", "..")  # current = README.md → its folder's parent, a real folder
    assert pump(lambda: len(launched) == 2)
    assert launched[1].resolve() == tmp_path.resolve()


# raw HTML as it reaches the page when the host filter misses something: the page's own
# policy (preview.js sanitizeTree) must still keep every network resource out
HOSTILE = (
    '<p><img id="i1" src="//host/a.png"><img id="i2" src="&#47;/host/b.png">'
    '<img id="i3" src="\\\\host\\share\\c.png"><img id="i4" src="file://host/s/d.png">'
    '<img id="i5" srcset="ok.png 1x, //host/e.png 2x"><img id="ok" src="data:image/gif;base64,'
    'R0lGODlhAQABAAAAACw="></p>'
    '<div id="st" style="background:url(//host/f.png); color: red">x</div>'
    '<svg><image id="si" href="//host/g.png"/><use id="su" href="file://host/s/h.svg#a"/>'
    '<a id="sa" xlink:href="https://example.com/svg"><text y="10">svg link</text></a></svg>'
    '<map name="m"><area id="ar" shape="rect" coords="0,0,10,10" href="https://example.com/area">'
    "</map>"
)


def test_page_policy_keeps_network_resources_out_and_catches_every_link(
    u3k, tmp_path: Path
) -> None:
    a = tmp_path / "a.md"
    a.write_text("# A\n", encoding="utf-8")
    view = _open(u3k, a)
    view.page.show_markdown("preview")
    preview = view.page.preview
    assert pump(lambda: preview is not None and preview.ready, timeout=15.0)
    # the file's own render first: arriving later, it would replace the document under test
    assert _wait_js(preview, "document.body.innerText", lambda t: "A" in t)
    assert pump(lambda: preview.rendered_chars > 0, timeout=5.0)
    links: list[tuple[str, str]] = []
    preview._link = lambda href, raw: links.append((href, raw))  # type: ignore[method-assign]
    doc = json.dumps({"html": HOSTILE, "baseUrl": tmp_path.as_uri() + "/", "key": "hostile"})
    preview.run_script(f"U3K.setDocument({doc});")
    assert _wait_js(preview, "document.getElementById('ok') !== null", lambda t: t == "true")
    loads = (
        "Array.prototype.map.call(document.querySelectorAll('#u3k-content *'), function (e) {"
        " return ['src','srcset','href','xlink:href'].map(function (n) {"
        " return e.getAttribute(n) || ''; }).join(' ') + ' ' + (e.getAttribute('style') || '');"
        " }).join('|')"
    )
    text = _js(preview, loads)
    assert "host" not in text.replace("example.com", ""), text
    assert "data:image/gif" in text and "color: red" in text
    # an area of an image map and an SVG link: the host decides, the shell never navigates
    preview.run_script("document.getElementById('ar').click();")
    assert pump(lambda: len(links) >= 1, timeout=5.0)
    svg = _js(preview, "document.querySelector('#u3k-content svg').outerHTML")
    preview.run_script(
        "(function () { var a = document.getElementById('sa');"
        " var t = a.querySelector('text') || a;"
        " t.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));"
        " })();"
    )
    assert pump(lambda: len(links) >= 2, timeout=5.0), (links, svg)
    assert [raw for _href, raw in links] == [
        "https://example.com/area",
        "https://example.com/svg",
    ]
    assert _js(preview, "location.href").endswith("shell.html")


def test_help_documentation_tab_navigates_in_place_with_history(u3k) -> None:
    from untitled3000.ui.docs_viewer import DocsPage

    assert u3k.run_command("help.open_docs")
    nb = u3k.notebook
    page = nb.GetPage(nb.GetSelection())
    assert isinstance(page, DocsPage)
    assert u3k.active_view() is None  # nothing to edit
    assert u3k.context_keys()["docs_active"]
    preview = page.preview
    assert pump(lambda: preview.ready, timeout=15.0)
    assert _wait_js(preview, "document.body.innerText", lambda t: "For users" in t)
    assert page.current is not None
    first = page.current[0]
    target = first.parent / "user" / "editing.md"
    preview._link(target.as_uri(), "user/editing.md")  # a click on a docs link
    assert page.current is not None and page.current[0] == target
    assert nb.GetPageCount() == 1  # same tab, no new one
    assert _wait_js(preview, "document.body.innerText", lambda t: "Multiple selections" in t)
    assert u3k.run_command("docs.back")
    assert page.current[0] == first
    assert _wait_js(preview, "document.body.innerText", lambda t: "For users" in t)
    assert u3k.run_command("docs.forward")
    assert page.current[0] == target
    # Help again reuses the tab
    assert u3k.run_command("help.settings_reference")
    assert nb.GetPageCount() == 1


@pytest.mark.skipif(sys.platform != "win32", reason="WebView2 CapturePreview")
def test_capture_web_view_returns_the_page_as_png(u3k, tmp_path: Path) -> None:
    """platform.capture_web_view (tools/gen_screenshots.py): ICoreWebView2::CapturePreview
    through COM — a PNG of the visible preview, as big as the web view."""
    from untitled3000 import platform

    p = tmp_path / "doc.md"
    p.write_text("# Title\n\nSome text.\n", encoding="utf-8")
    view = _open(u3k, p)
    assert u3k.run_command("markdown.toggle_preview")
    preview = view.page.preview
    assert preview is not None
    assert pump(lambda: preview.ready and preview.rendered_chars > 0, timeout=15.0)
    box: list[bytes | None] = []
    assert platform.capture_web_view(preview.web.GetNativeBackend(), box.append)
    assert pump(lambda: bool(box), timeout=10.0)
    png = box[0]
    assert png is not None and png.startswith(b"\x89PNG")
    img = wx.Bitmap.FromPNGData(png).ConvertToImage()
    assert img.IsOk()
    assert img.GetSize() == preview.web.GetClientSize()
    assert not platform.capture_web_view(None, box.append)  # not a web view
