"""Help: About — the logo, the version and the versions of what the editor runs on.

The logo (``data/images/logo.png``, 960x320, transparent background, dark ink) sits on a
light card in every theme: its dark lettering would vanish on a dark dialog.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import wx
import wx.adv

from untitled3000 import __version__
from untitled3000.core.paths import package_data_dir

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

LOGO_WIDTH = 480  # logical pixels; the 960-px file covers 200 % displays
CARD_COLOUR = "#ffffff"
AUTHOR = "Marcin Staniszczak"
AUTHOR_URL = "https://github.com/mstaniszczak"
COPYRIGHT = f"© 2026 {AUTHOR} and contributors · MIT licence"


def logo_bundle(width: int = LOGO_WIDTH) -> wx.BitmapBundle | None:
    """The logo at ``width`` (and 2x) logical pixels, or None when the file is missing."""
    path = package_data_dir() / "images" / "logo.png"
    if not path.is_file():
        return None
    img = wx.Image(str(path), wx.BITMAP_TYPE_PNG)
    if not img.IsOk():
        return None
    bitmaps = []
    for w in (width, width * 2):
        w = min(w, img.GetWidth())
        h = round(img.GetHeight() * w / img.GetWidth())
        bitmaps.append(wx.Bitmap(img.Scale(w, h, wx.IMAGE_QUALITY_HIGH)))
    return wx.BitmapBundle.FromBitmaps(bitmaps)


def version_text() -> str:
    import wx.stc as stc

    from untitled3000.core import bundled

    scintilla = stc.StyledTextCtrl.GetLibraryVersionInfo().ToString()
    from untitled3000.core import semver

    dev = " (development build)" if semver.is_development(__version__) else ""
    lines = [
        f"Version {__version__}{dev}",
        "",
        f"Python {sys.version.split()[0]}",
        f"wxPython {wx.version()}",
        scintilla,
    ]
    tools = bundled.versions()  # empty when run from source
    if tools:
        lines += ["", "Bundled tools:", *(f"{k} {v}" for k, v in tools.items())]
    return "\n".join(lines)


class AboutDialog(wx.Dialog):
    def __init__(self, parent: MainFrame | None) -> None:
        super().__init__(parent, title="About Untitled 3000")
        # Every width is explicit: on macOS a StaticBitmap of a bundle / a HyperlinkCtrl may
        # report an oversized best size and the fitted dialog spanned the whole screen.
        pad = self.FromDIP(18)
        content_w = self.FromDIP(LOGO_WIDTH)
        outer = wx.BoxSizer(wx.VERTICAL)
        bundle = logo_bundle()
        if bundle is not None:
            card = wx.Panel(self)
            card.SetBackgroundColour(wx.Colour(CARD_COLOUR))
            self.logo = wx.StaticBitmap(card, bitmap=bundle)
            logo_size = self.FromDIP(wx.Size(LOGO_WIDTH, LOGO_WIDTH // 3))
            self.logo.SetMinSize(logo_size)
            self.logo.SetMaxSize(logo_size)
            s = wx.BoxSizer(wx.VERTICAL)
            s.Add(self.logo, 0, wx.ALL | wx.ALIGN_CENTER, self.FromDIP(18))
            card.SetSizer(s)
            outer.Add(card, 0, wx.EXPAND)
        else:
            self.logo = None
            title = wx.StaticText(self, label="Untitled 3000")
            title.SetFont(title.GetFont().Scaled(2.0).Bold())
            outer.Add(title, 0, wx.ALL | wx.ALIGN_CENTER, self.FromDIP(16))
        self.info = wx.StaticText(self, label=version_text(), style=wx.ALIGN_CENTER_HORIZONTAL)
        self.info.Wrap(content_w)
        outer.Add(self.info, 0, wx.TOP | wx.LEFT | wx.RIGHT | wx.ALIGN_CENTER, self.FromDIP(14))
        author = wx.BoxSizer(wx.HORIZONTAL)
        self.author = wx.StaticText(self, label=f"Created by {AUTHOR} · ")
        author.Add(self.author, 0, wx.ALIGN_CENTER_VERTICAL)
        link = wx.adv.HyperlinkCtrl(self, label=AUTHOR_URL.removeprefix("https://"), url=AUTHOR_URL)
        dc = wx.ClientDC(self)
        dc.SetFont(link.GetFont())
        tw, _th = dc.GetTextExtent(link.GetLabel())
        link.SetMaxSize(wx.Size(tw + self.FromDIP(8), -1))  # never wider than its text
        author.Add(link, 0, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(author, 0, wx.TOP | wx.ALIGN_CENTER, self.FromDIP(12))
        note = wx.StaticText(self, label=COPYRIGHT)
        note.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        outer.Add(note, 0, wx.ALL | wx.ALIGN_CENTER, self.FromDIP(10))
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        copy = wx.Button(self, label="Copy Version Info")
        copy.Bind(wx.EVT_BUTTON, self._copy)
        buttons.Add(copy, 0, wx.RIGHT, self.FromDIP(8))
        ok = wx.Button(self, wx.ID_OK)
        ok.SetDefault()
        buttons.Add(ok)
        outer.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, self.FromDIP(12))
        self.SetSizer(outer)
        best = outer.CalcMin()
        width = min(best.width, content_w + 2 * pad)
        self.SetClientSize(wx.Size(width, best.height))
        self.SetMaxClientSize(wx.Size(content_w + 2 * pad, -1))
        self.CentreOnParent()

    def _copy(self, _evt: wx.CommandEvent) -> None:
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(f"Untitled 3000\n{version_text()}"))
            finally:
                wx.TheClipboard.Close()
