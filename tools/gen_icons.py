"""Write the application icon in every format the packages need, from the artwork.

    uv run python tools/gen_icons.py

Outputs (committed; re-run only when the design changes):

* ``src/untitled3000/data/icons/untitled3000-<size>.png`` — window icons (16…256 px), also the
  AppImage / ``.desktop`` icon (256 px);
* ``packaging/icons/untitled3000.ico`` — Windows exe + installer (PNG-compressed entries,
  16…256 px; Windows Vista and later read those);
* ``packaging/icons/untitled3000.icns`` — macOS bundle icon (PNG entries ``ic07``…``ic10``,
  128…1024 px; written by hand, so no ``iconutil`` / Mac is needed to regenerate it).

The design: the artwork in ``packaging/icons/untitled3000-source.png`` (a retro CRT terminal
with a prompt and a sparkle, the same as the logo in ``data/images/logo.png``).
"""

from __future__ import annotations

import io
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
ICNS_TYPES = ((b"ic07", 128), (b"ic08", 256), (b"ic09", 512), (b"ic10", 1024))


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
    (PACKAGING_ICONS / "untitled3000.icns").write_bytes(
        icns_bytes([(kind, png_bytes(master, s)) for kind, s in ICNS_TYPES])
    )
    print(f"icons written to {DATA_ICONS} and {PACKAGING_ICONS}")


if __name__ == "__main__":
    main()
