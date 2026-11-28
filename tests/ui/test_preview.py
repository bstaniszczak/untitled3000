"""Markdown preview inside Markdown tabs, in a real WebView2 (skipped without the runtime)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
import wx

from tests.ui.conftest import pump
from untitled3000.ui.preview import webview_available

pytestmark = pytest.mark.skipif(not webview_available(), reason="no WebView2 runtime")


def _js(preview, script: str, timeout: float = 5.0) -> str:
    """Evaluate ``script`` asynchronously (a synchronous RunScript inside a secondary event
    loop never returns) and wait for EVT_WEBVIEW_SCRIPT_RESULT."""
    import wx.html2 as html2

    box: list[str] = []

    def got(evt) -> None:
        box.append(evt.GetString())

    web = preview.web
    web.Bind(html2.EVT_WEBVIEW_SCRIPT_RESULT, got)
    try:
        web.RunScriptAsync(script)
        assert pump(lambda: bool(box), timeout=timeout), script
    finally:
        web.Unbind(html2.EVT_WEBVIEW_SCRIPT_RESULT, handler=got)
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


@pytest.mark.skipif(
    sys.platform == "linux",
    reason="results come through RunScript: WebKitGTK blocks its eval() (page CSP)",
)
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


@pytest.mark.skipif(
    sys.platform == "linux",
    reason="results come through RunScript: WebKitGTK blocks its eval() (page CSP)",
)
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


@pytest.mark.skipif(
    sys.platform == "linux",
    reason="results come through RunScript: WebKitGTK blocks its eval() (page CSP)",
)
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
