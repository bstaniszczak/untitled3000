"""Write the application icon in every format the packages need, from the artwork.

    uv run python tools/gen_icons.py

Outputs (committed; re-run only when the design changes):

* ``src/untitled3000/data/icons/untitled3000-<size>.png`` — window icons (16…256 px), also the
  AppImage / ``.desktop`` icon (256 px);
* ``packaging/icons/untitled3000.ico`` — Windows exe + installer (PNG-compressed entries,
  16…256 px; Windows Vista and later read those);
* ``packaging/icons/untitled3000.icns`` — macOS bundle icon (PNG entries ``ic07``…``ic14``,
  32…1024 px; written by hand, so no ``iconutil`` / Mac is needed to regenerate it).

macOS gets its own composition (:func:`mac_master`): since Big Sur app icons are a rounded
square ("squircle") plate on Apple's icon grid, and macOS 26+ puts any other shape — like the
bare transparent artwork — into a small grey plate of its own. The artwork sits large on a
purple plate (824 px of the 1024 px canvas, the grid's margin left transparent for the
system's shadow); Windows and Linux keep the bare artwork.

The design: the artwork in ``packaging/icons/untitled3000-source.png`` (a retro CRT terminal
with a prompt and a sparkle, the same as the logo in ``data/images/logo.png``).
"""

from __future__ import annotations

import io
import math
import struct
from pathlib import Path

import wx

ROOT = Path(__file__).resolve().parents[1]
DATA_ICONS = ROOT / "src" / "untitled3000" / "data" / "icons"
PACKAGING_ICONS = ROOT / "packaging" / "icons"
# the artwork (a retro CRT terminal with a sparkle; 1024 px, transparent background)
SOURCE = PACKAGING_ICONS / "untitled3000-source.png"

MASTER = 1024
WINDOW_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_TYPES = (
    (b"ic11", 32),  # 16 pt @2x
    (b"ic12", 64),  # 32 pt @2x
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic13", 256),  # 128 pt @2x
    (b"ic09", 512),
    (b"ic14", 512),  # 256 pt @2x
    (b"ic10", 1024),
)
# Apple's macOS icon grid (1024 px canvas): the plate and the artwork on it
MAC_PLATE = 824  # px, centred: a 100 px transparent margin for the system's shadow
MAC_SUPERELLIPSE = 5.0  # exponent of the plate's continuous-corner outline
MAC_ART = 0.80  # the artwork's longer side, relative to the plate
# a deep purple gradient: the plate stands out in the Dock, and both the light purple monitor
# body and the artwork's dark outline read on it
MAC_PLATE_TOP = (140, 80, 225)
MAC_PLATE_BOTTOM = (98, 44, 178)


def load_master(size: int = MASTER) -> wx.Image:
    """The artwork (``packaging/icons/untitled3000-source.png``) at ``size`` px, with alpha."""
    img = wx.Image(str(SOURCE), wx.BITMAP_TYPE_PNG)
    if not img.IsOk():
        raise RuntimeError(f"cannot read {SOURCE}")
    if not img.HasAlpha():
        img.InitAlpha()
    if (img.GetWidth(), img.GetHeight()) != (size, size):
        img = img.Scale(size, size, wx.IMAGE_QUALITY_HIGH)
    return img


def _art_bbox(img: wx.Image, threshold: int = 16) -> wx.Rect:
    """The bounding box of the artwork's visible pixels."""
    w, h = img.GetWidth(), img.GetHeight()
    alpha = img.GetAlphaBuffer()
    xs = [x for x in range(w) if any(alpha[y * w + x] > threshold for y in range(0, h, 2))]
    ys = [y for y in range(h) if any(alpha[y * w + x] > threshold for x in range(0, w, 2))]
    return wx.Rect(xs[0], ys[0], xs[-1] - xs[0] + 1, ys[-1] - ys[0] + 1)


def _superellipse(gc: wx.GraphicsContext, x: float, y: float, size: float) -> wx.GraphicsPath:
    path = gc.CreatePath()
    r = size / 2
    steps = 720
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        px = x + r + r * math.copysign(abs(c) ** (2 / MAC_SUPERELLIPSE), c)
        py = y + r + r * math.copysign(abs(s) ** (2 / MAC_SUPERELLIPSE), s)
        if i == 0:
            path.MoveToPoint(px, py)
        else:
            path.AddLineToPoint(px, py)
    path.CloseSubpath()
    return path


def mac_master(art: wx.Image, size: int = MASTER) -> wx.Image:
    """The macOS icon: the artwork, large, on a squircle plate on Apple's icon grid."""
    bmp = wx.Bitmap(size, size, 32)
    bmp.UseAlpha()
    dc = wx.MemoryDC(bmp)
    dc.SetBackground(wx.Brush(wx.Colour(0, 0, 0, 0)))
    dc.Clear()
    gc = wx.GraphicsContext.Create(dc)
    plate = MAC_PLATE * size / MASTER
    margin = (size - plate) / 2
    gc.SetPen(wx.TRANSPARENT_PEN)
    gc.SetBrush(
        gc.CreateLinearGradientBrush(
            0, margin, 0, margin + plate, wx.Colour(*MAC_PLATE_TOP), wx.Colour(*MAC_PLATE_BOTTOM)
        )
    )
    gc.FillPath(_superellipse(gc, margin, margin, plate))
    box = _art_bbox(art)
    cropped = art.GetSubImage(box)
    scale = plate * MAC_ART / max(box.width, box.height)
    w, h = round(box.width * scale), round(box.height * scale)
    cropped = cropped.Scale(w, h, wx.IMAGE_QUALITY_HIGH)
    gc.DrawBitmap(wx.Bitmap(cropped), (size - w) / 2, (size - h) / 2, w, h)
    del gc
    dc.SelectObject(wx.NullBitmap)
    return bmp.ConvertToImage()


def png_bytes(img: wx.Image, size: int) -> bytes:
    scaled = img.Scale(size, size, wx.IMAGE_QUALITY_HIGH) if img.GetWidth() != size else img
    stream = io.BytesIO()
    if not scaled.SaveFile(stream, wx.BITMAP_TYPE_PNG):
        raise RuntimeError(f"PNG encoding failed at {size}px")
    return stream.getvalue()


def ico_bytes(pngs: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = len(header) + 16 * len(pngs)
    entries, blobs = b"", b""
    for size, data in pngs:
        dim = 0 if size >= 256 else size  # 0 means 256
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return header + entries + blobs


def icns_bytes(chunks: list[tuple[bytes, bytes]]) -> bytes:
    body = b"".join(kind + struct.pack(">I", 8 + len(data)) + data for kind, data in chunks)
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def main() -> None:
    _app = wx.App(False)
    master = load_master()
    DATA_ICONS.mkdir(parents=True, exist_ok=True)
    PACKAGING_ICONS.mkdir(parents=True, exist_ok=True)
    for size in WINDOW_SIZES:
        (DATA_ICONS / f"untitled3000-{size}.png").write_bytes(png_bytes(master, size))
    (PACKAGING_ICONS / "untitled3000.ico").write_bytes(
        ico_bytes([(s, png_bytes(master, s)) for s in ICO_SIZES])
    )
    mac = mac_master(master)
    (PACKAGING_ICONS / "untitled3000.icns").write_bytes(
        icns_bytes([(kind, png_bytes(mac, s)) for kind, s in ICNS_TYPES])
    )
    print(f"icons written to {DATA_ICONS} and {PACKAGING_ICONS}")


if __name__ == "__main__":
    main()
