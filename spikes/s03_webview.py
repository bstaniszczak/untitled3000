"""Spike 3: wx.html2 backend availability (Edge/WebView2), SetPage + RunScript round-trip.

Run: uv run python spikes/s03_webview.py
"""

from __future__ import annotations

import time

import wx
import wx.html2 as html2

HTML = """<!doctype html><html><head><meta charset="utf-8">
<style>body{background:#1e1e1e;color:#ddd;font-family:sans-serif}</style></head>
<body><h1 id="h">Hello WebView2</h1>
<div style="height:3000px">tall</div>
<script>
  window.addEventListener('scroll', () => {
    window.chrome && window.chrome.webview
      ? window.chrome.webview.postMessage('scroll:' + window.scrollY) : null;
  });
</script></body></html>"""


class Frame(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title="spike webview", size=(800, 600))
        print("Edge available:", html2.WebView.IsBackendAvailable(html2.WebViewBackendEdge))
        print("IE available  :", html2.WebView.IsBackendAvailable(html2.WebViewBackendIE))
        try:
            info = html2.WebView.GetBackendVersionInfo(html2.WebViewBackendEdge)
            print("Edge version  :", info.ToString())
        except Exception as e:  # noqa: BLE001
            print("GetBackendVersionInfo failed:", e)
        self.t0 = time.perf_counter()
        self.wv = html2.WebView.New(self, backend=html2.WebViewBackendEdge)
        print("created backend:", type(self.wv).__name__, "in",
              round((time.perf_counter() - self.t0) * 1000), "ms")
        has_handler = hasattr(self.wv, "AddScriptMessageHandler")
        print("AddScriptMessageHandler:", has_handler)
        if has_handler:
            ok = self.wv.AddScriptMessageHandler("wx")
            print("  registered 'wx' handler:", ok)
            self.wv.Bind(html2.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, self.on_msg)
        self.wv.Bind(html2.EVT_WEBVIEW_LOADED, self.on_loaded)
        self.wv.SetPage(HTML.replace("window.chrome.webview.postMessage", "window.wx.postMessage")
                        .replace("window.chrome && window.chrome.webview", "window.wx"), "")
        self.msgs: list[str] = []
        wx.CallLater(8000, self.finish)

    def on_loaded(self, _evt: wx.Event) -> None:
        print("loaded in", round((time.perf_counter() - self.t0) * 1000), "ms")
        ok, res = self.wv.RunScript("document.getElementById('h').textContent")
        print("RunScript:", ok, repr(res))
        self.wv.RunScript("window.scrollTo(0, 500)")
        wx.CallLater(800, self.finish)

    def on_msg(self, evt: html2.WebViewEvent) -> None:
        self.msgs.append(evt.GetString())

    def finish(self) -> None:
        if not self:
            return
        print("script messages received:", self.msgs[:3])
        self.Close()


def main() -> None:
    app = wx.App(False)
    Frame().Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
