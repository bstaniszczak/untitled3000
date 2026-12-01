"""Reading and writing text files: encoding/BOM/EOL detection, safe (atomic) save.

Decoding order: BOM (UTF-8, UTF-16 LE/BE) → strict UTF-8 → fallback encoding (default: the
system ANSI code page, e.g. cp1250 on Polish Windows). EOLs are *not* converted on load —
the editor keeps the text as-is and only uses the detected EOL for new lines.

The stat of a loaded file is taken from the open handle *before* reading it: a write that
lands during the read then leaves a newer ``(mtime, size)`` than the one recorded, and the
file watcher reports it. On file systems with a coarse mtime (FAT/exFAT: 2 s) a same-size
rewrite within the same tick stays invisible to ``(mtime, size)``; for a snapshot that
fresh (:func:`mtime_ambiguous`) the loaded text carries a :func:`content_hash` of its bytes
so the editor can compare the disk content once the tick is over.

Undecodable bytes become U+FFFD and saving would write those, losing the original bytes for
good. Such a load is marked ``lossy`` and carries ``suggested`` encodings that decode the
same bytes without loss (:func:`suggest_encodings`), so the editor can warn before saving and
point to the right encoding instead of guessing one silently.
"""

from __future__ import annotations

import codecs
import hashlib
import locale
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from untitled3000.core.safe_write import (
    atomic_write,
    in_place_fallback_ok,
    link_target,
    write_in_place,
)

log = logging.getLogger(__name__)

COARSE_MTIME_NS = 2_000_000_000  # FAT/exFAT write-time resolution

# single-byte encodings worth suggesting for a file that is not valid in the one used, most
# likely first after the user's own; the last two decode any byte sequence
SUGGESTED_ENCODINGS = ("cp1250", "cp1252", "iso8859-2", "iso8859-15", "cp852", "latin-1")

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
    # content_hash of the bytes when (mtime_ns, size) is too fresh to trust (mtime_ambiguous)
    digest: bytes | None = None
    # undecodable bytes were replaced by U+FFFD (saving writes those, not the original bytes)
    lossy: bool = False
    # codec names that decode the same bytes without loss, best first (only when lossy)
    suggested: tuple[str, ...] = ()
    # ``defer_text``: the UTF-8 bytes of the text (BOM stripped) instead of ``text`` (left
    # empty) -- the editor hands them to Scintilla as they are (SetTextRaw)
    raw: bytes | None = None


_TITLES = {
    "utf-8": "UTF-8",
    "cp1250": "Windows-1250 (Central European)",
    "cp1252": "Windows-1252 (Western)",
    "iso8859-2": "ISO-8859-2 (Latin-2)",
    "iso8859-15": "ISO-8859-15 (Latin-9)",
    "iso8859-1": "ISO-8859-1 (Latin-1)",
    "cp852": "CP852 (DOS Central European)",
}


def encoding_title(name: str) -> str:
    """A readable name of an encoding (``cp1250`` → ``Windows-1250 (Central European)``)."""
    enc = _codec_name(name) or name
    return _TITLES.get(enc, TextFormat(enc).encoding_label)


class Decoded(NamedTuple):
    text: str
    encoding: str  # codecs name
    bom: bool
    lossy: bool  # undecodable bytes became U+FFFD


class BinaryFileError(ValueError):
    pass


def system_encoding() -> str:
    try:
        return locale.getencoding()
    except AttributeError:  # pragma: no cover - py < 3.11
        return locale.getpreferredencoding(False)


def resolve_encoding(name: str) -> str:
    return system_encoding() if name in ("", "system") else name


_BINARY_PROBE = 8192  # bytes looked at by looks_binary


def looks_binary(data: bytes) -> bool:
    head = data[:_BINARY_PROBE]
    if any(head.startswith(bom) for bom, enc in _BOMS if enc.startswith("utf-16")):
        return False
    return b"\x00" in head


def _decode(data: bytes, enc: str) -> tuple[str, bool]:
    """``(text, lossy)``: strict if possible, else undecodable bytes become U+FFFD."""
    try:
        return data.decode(enc), False
    except UnicodeDecodeError:
        return data.decode(enc, errors="replace"), True


def _valid_utf8(data: bytes) -> bool:
    """Is ``data`` strict UTF-8 (ASCII is answered without decoding)?"""
    if data.isascii():
        return True
    dec = codecs.getincrementaldecoder("utf-8")()
    view = memoryview(data)
    try:  # in 1 MB steps: the decoded pieces are dropped at once, no str of the whole file
        for i in range(0, len(view), 1 << 20):
            dec.decode(view[i : i + (1 << 20)])
        dec.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def decode_detect(data: bytes, fallback_encoding: str = "system") -> Decoded:
    """BOM → strict UTF-8 → ``fallback_encoding``; ``lossy`` when bytes were replaced."""
    for bom, enc in _BOMS:
        if data.startswith(bom):
            text, lossy = _decode(data[len(bom) :], enc)
            return Decoded(text, enc, True, lossy)
    try:
        return Decoded(data.decode("utf-8"), "utf-8", False, False)
    except UnicodeDecodeError:
        enc = codecs.lookup(resolve_encoding(fallback_encoding)).name
        text, lossy = _decode(data, enc)
        return Decoded(text, enc, False, lossy)


def decode_bytes(data: bytes, fallback_encoding: str = "system") -> tuple[str, str, bool]:
    """Return ``(text, encoding, had_bom)`` (:func:`decode_detect` without the loss flag)."""
    d = decode_detect(data, fallback_encoding)
    return d.text, d.encoding, d.bom


def suggest_encodings(
    data: bytes, *, prefer: tuple[str, ...] = (), exclude: str = ""
) -> tuple[str, ...]:
    """Codec names that decode ``data`` without loss: ``prefer`` first (e.g. the fallback
    setting), then UTF-8 and :data:`SUGGESTED_ENCODINGS`; never ``exclude`` (the one that
    failed) nor UTF-16 (almost any even-length bytes "decode" as UTF-16)."""
    out: list[str] = []
    skip = {_codec_name(exclude)} if exclude else set()
    for name in (*prefer, "utf-8", *SUGGESTED_ENCODINGS):
        enc = _codec_name(resolve_encoding(name))
        if not enc or enc in skip or enc in out or enc.startswith("utf-16"):
            continue
        try:
            data.decode(enc)
        except UnicodeDecodeError:
            continue
        out.append(enc)
    return tuple(out)


def _codec_name(name: str) -> str:
    try:
        return codecs.lookup(name).name
    except LookupError:
        return ""


def detect_eol(text: str | bytes, default: str = "\n") -> tuple[str, bool]:
    """Return ``(majority_eol, mixed)``; ``default`` if the text has no line breaks (also
    for UTF-8 ``bytes``)."""
    nl: tuple[Any, ...] = (b"\r\n", b"\n", b"\r") if isinstance(text, bytes) else EOLS
    crlf = text.count(nl[0])
    lf = text.count(nl[1]) - crlf
    cr = text.count(nl[2]) - crlf
    counts = {"\r\n": crlf, "\n": lf, "\r": cr}
    present = [e for e, c in counts.items() if c]
    if not present:
        return default, False
    best = max(EOLS, key=lambda e: (counts[e], e == default))
    return best, len(present) > 1


def decode_forced(data: bytes, encoding: str) -> tuple[str, bool, bool]:
    """Decode with a forced encoding (Reopen with Encoding). Returns ``(text, had_bom,
    lossy)``; a BOM matching the encoding is stripped, undecodable bytes become U+FFFD."""
    enc = codecs.lookup(resolve_encoding(encoding)).name
    for bom, bom_enc in _BOMS:
        if data.startswith(bom) and codecs.lookup(bom_enc).name == enc:
            text, lossy = _decode(data[len(bom) :], enc)
            return text, True, lossy
    text, lossy = _decode(data, enc)
    return text, False, lossy


def decode_with(data: bytes, encoding: str) -> tuple[str, bool]:
    """:func:`decode_forced` without the loss flag: ``(text, had_bom)``."""
    text, bom, _lossy = decode_forced(data, encoding)
    return text, bom


def mtime_ambiguous(
    mtime_ns: int, observed_at_ns: int, *, granularity_ns: int = COARSE_MTIME_NS
) -> bool:
    """True if a snapshot taken at ``observed_at_ns`` (``time.time_ns()``) of a file with
    ``mtime_ns`` could miss a later same-size write that keeps the same mtime tick.

    That is the case when the file was modified within ``granularity_ns`` before the snapshot
    (or the clocks disagree and the mtime lies in the future).
    """
    return observed_at_ns - mtime_ns < granularity_ns


def content_hash(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest()


class FileTooLargeError(ValueError):
    """The file is bigger than the caller wanted to read (e.g. a Goto Anything preview)."""

    def __init__(self, path: str, size: int) -> None:
        super().__init__(path)
        self.size = size


def read_snapshot(
    path: Path, *, text_only: bool = False, max_size: int | None = None
) -> tuple[bytes, os.stat_result, bytes | None]:
    """``(data, stat, digest)`` of one open file: the stat is taken from the handle before
    reading (never newer than the bytes); ``digest`` is the :func:`content_hash` when the
    stat is too fresh to tell later same-size writes apart (:func:`mtime_ambiguous`).

    ``text_only``: raise :class:`BinaryFileError` after reading only the first 8 kB when they
    look binary; ``max_size``: raise :class:`FileTooLargeError` above it without reading
    (review W-13: a preview read whole multi-gigabyte files before either check).
    """
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if max_size is not None and st.st_size > max_size:
            raise FileTooLargeError(str(path), st.st_size)
        if text_only:
            if looks_binary(f.read(_BINARY_PROBE)):
                raise BinaryFileError(str(path))
            f.seek(0)
        data = f.read()
    digest = content_hash(data) if mtime_ambiguous(st.st_mtime_ns, time.time_ns()) else None
    return data, st, digest


def read_text_file_as(path: Path, encoding: str, *, default_eol: str = "\n") -> LoadedText:
    data, st, digest = read_snapshot(path)
    text, bom, lossy = decode_forced(data, encoding)
    eol, mixed = detect_eol(text, default_eol)
    enc = codecs.lookup(resolve_encoding(encoding)).name
    fmt = TextFormat(enc, bom, eol)
    suggested = suggest_encodings(data, exclude=enc) if lossy and not bom else ()
    return LoadedText(
        text,
        fmt,
        mixed,
        st.st_mtime_ns,
        st.st_size,
        digest=digest,
        lossy=lossy,
        suggested=suggested,
    )


def read_text_file(
    path: Path,
    *,
    fallback_encoding: str = "system",
    default_eol: str = "\n",
    allow_binary: bool = False,
    max_size: int | None = None,
    defer_text: bool = False,
) -> LoadedText:
    """Read and decode ``path``. ``defer_text``: for valid UTF-8 (with or without BOM) skip
    building the ``str`` -- ``raw`` holds the bytes for ``SetTextRaw`` and ``text`` is empty
    (a 200 MB file otherwise lives as bytes + str + the toolkit's copies, review W-31)."""
    data, st, digest = read_snapshot(path, text_only=not allow_binary, max_size=max_size)
    if not allow_binary and looks_binary(data):  # it grew a NUL meanwhile
        raise BinaryFileError(str(path))
    if defer_text:
        bom = data.startswith(codecs.BOM_UTF8)
        body = data[len(codecs.BOM_UTF8) :] if bom else data
        # a NUL would end SetTextRaw's string early: such a file takes the str path
        if b"\x00" not in body and _valid_utf8(body):
            eol, mixed = detect_eol(body, default_eol)
            return LoadedText(
                "",
                TextFormat("utf-8", bom, eol),
                mixed,
                st.st_mtime_ns,
                st.st_size,
                digest=digest,
                raw=body,
            )
    text, enc, bom, lossy = decode_detect(data, fallback_encoding)
    eol, mixed = detect_eol(text, default_eol)
    fmt = TextFormat(enc, bom, eol)
    suggested = ()
    if lossy and not bom:
        suggested = suggest_encodings(data, prefer=(fallback_encoding,), exclude=enc)
    return LoadedText(
        text,
        fmt,
        mixed,
        st.st_mtime_ns,
        st.st_size,
        digest=digest,
        lossy=lossy,
        suggested=suggested,
    )


def encode_text(text: str, fmt: TextFormat) -> bytes:
    body = text.encode(fmt.encoding, errors="strict")
    if fmt.bom:
        for bom, enc in _BOMS:
            if enc == fmt.encoding:
                return bom + body
    return body


def with_bom(raw: bytes, fmt: TextFormat) -> bytes:
    """UTF-8 ``raw`` (e.g. Scintilla's bytes) as the file content for a ``utf-8`` format."""
    return codecs.BOM_UTF8 + raw if fmt.bom else raw


def write_text_file(
    path: Path, text: str, fmt: TextFormat, *, atomic: bool = True
) -> os.stat_result:
    """Write ``text``; returns the new stat. Atomic = a uniquely named, exclusively created
    temp file in the same dir + replace (:mod:`~untitled3000.core.safe_write`).

    Symlinks are followed (the link stays a link) and the file's permission bits are kept.
    Only when the atomic way is refused for permission / sharing reasons (no right to
    create a file in the folder, a locked target, a cross-device replace) is the file
    written in place. Any other failure (disk full, I/O error) raises and leaves the file
    on disk as it was: an in-place write would truncate it before failing the same way.
    """
    return write_bytes_file(path, encode_text(text, fmt), atomic=atomic)


def write_bytes_file(path: Path, data: bytes, *, atomic: bool = True) -> os.stat_result:
    """Write ``data`` like :func:`write_text_file` (unique exclusive temp file + replace,
    symlinks followed, mode kept; in place only after a permission / sharing refusal)."""
    target = link_target(path)
    if atomic:
        try:
            atomic_write(target, data, follow_links=False)
        except OSError as e:
            if not in_place_fallback_ok(e):
                raise
            log.info("atomic save of %s refused (%s): writing in place", target, e)
        else:
            return target.stat()
    write_in_place(target, data)
    return target.stat()
