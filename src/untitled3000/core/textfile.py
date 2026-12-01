"""Reading and writing text files: encoding/BOM/EOL detection, safe (atomic) save.

Decoding order: BOM (UTF-8, UTF-16 LE/BE) → strict UTF-8 → fallback encoding (default: the
system ANSI code page, e.g. cp1250 on Polish Windows). EOLs are *not* converted on load —
the editor keeps the text as-is and only uses the detected EOL for new lines.
"""

from __future__ import annotations

import codecs
import contextlib
import locale
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

EOLS = ("\r\n", "\n", "\r")
_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


@dataclass(frozen=True, slots=True)
class TextFormat:
    encoding: str = "utf-8"
    bom: bool = False
    eol: str = "\n"

    @property
    def eol_name(self) -> str:
        return {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}[self.eol]

    @property
    def encoding_label(self) -> str:
        label = {"utf-8": "UTF-8", "utf-16-le": "UTF-16 LE", "utf-16-be": "UTF-16 BE"}.get(
            self.encoding, self.encoding
        )
        return f"{label} with BOM" if self.bom else label


@dataclass(frozen=True, slots=True)
class LoadedText:
    text: str
    fmt: TextFormat
    mixed_eol: bool
    mtime_ns: int
    size: int


class BinaryFileError(ValueError):
    pass


def system_encoding() -> str:
    try:
        return locale.getencoding()
    except AttributeError:  # pragma: no cover - py < 3.11
        return locale.getpreferredencoding(False)


def resolve_encoding(name: str) -> str:
    return system_encoding() if name in ("", "system") else name


def looks_binary(data: bytes) -> bool:
    head = data[:8192]
    if any(head.startswith(bom) for bom, enc in _BOMS if enc.startswith("utf-16")):
        return False
    return b"\x00" in head


def decode_bytes(data: bytes, fallback_encoding: str = "system") -> tuple[str, str, bool]:
    """Return ``(text, encoding, had_bom)``."""
    for bom, enc in _BOMS:
        if data.startswith(bom):
            return data[len(bom) :].decode(enc, errors="replace"), enc, True
    try:
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        enc = resolve_encoding(fallback_encoding)
        return data.decode(enc, errors="replace"), codecs.lookup(enc).name, False


def detect_eol(text: str, default: str = "\n") -> tuple[str, bool]:
    """Return ``(majority_eol, mixed)``; ``default`` if the text has no line breaks."""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    counts = {"\r\n": crlf, "\n": lf, "\r": cr}
    present = [e for e, c in counts.items() if c]
    if not present:
        return default, False
    best = max(EOLS, key=lambda e: (counts[e], e == default))
    return best, len(present) > 1


def decode_with(data: bytes, encoding: str) -> tuple[str, bool]:
    """Decode with a forced encoding (Reopen with Encoding). Returns ``(text, had_bom)``;
    a BOM matching the encoding is stripped, undecodable bytes become U+FFFD."""
    enc = codecs.lookup(resolve_encoding(encoding)).name
    for bom, bom_enc in _BOMS:
        if data.startswith(bom) and codecs.lookup(bom_enc).name == enc:
            return data[len(bom) :].decode(enc, errors="replace"), True
    return data.decode(enc, errors="replace"), False


def read_text_file_as(path: Path, encoding: str, *, default_eol: str = "\n") -> LoadedText:
    data = path.read_bytes()
    st = path.stat()
    text, bom = decode_with(data, encoding)
    eol, mixed = detect_eol(text, default_eol)
    enc = codecs.lookup(resolve_encoding(encoding)).name
    return LoadedText(text, TextFormat(enc, bom, eol), mixed, st.st_mtime_ns, st.st_size)


def read_text_file(
    path: Path,
    *,
    fallback_encoding: str = "system",
    default_eol: str = "\n",
    allow_binary: bool = False,
) -> LoadedText:
    data = path.read_bytes()
    st = path.stat()
    if not allow_binary and looks_binary(data):
        raise BinaryFileError(str(path))
    text, enc, bom = decode_bytes(data, fallback_encoding)
    eol, mixed = detect_eol(text, default_eol)
    return LoadedText(text, TextFormat(enc, bom, eol), mixed, st.st_mtime_ns, st.st_size)


def encode_text(text: str, fmt: TextFormat) -> bytes:
    body = text.encode(fmt.encoding, errors="strict")
    if fmt.bom:
        for bom, enc in _BOMS:
            if enc == fmt.encoding:
                return bom + body
    return body


def write_text_file(
    path: Path, text: str, fmt: TextFormat, *, atomic: bool = True
) -> os.stat_result:
    """Write ``text``; returns the new stat. Atomic = temp file in the same dir + replace.

    Symlinks are followed (the link stays a link). If the atomic replace is not possible
    (permissions, locked file, odd network filesystems) it falls back to an in-place write.
    """
    return write_bytes_file(path, encode_text(text, fmt), atomic=atomic)


def write_bytes_file(path: Path, data: bytes, *, atomic: bool = True) -> os.stat_result:
    """Write ``data`` like :func:`write_text_file` (atomic replace, symlinks followed)."""
    target = path.resolve() if path.is_symlink() else path
    if atomic:
        tmp = target.with_name(f".{target.name}.u3k-tmp-{os.getpid()}")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if target.exists():
                with contextlib.suppress(OSError):
                    shutil.copymode(target, tmp)
            os.replace(tmp, target)
            return target.stat()
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
    with open(target, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return target.stat()
