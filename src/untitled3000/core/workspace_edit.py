"""Applying a language server's ``WorkspaceEdit`` safely (no wx; the UI drives it).

:func:`~untitled3000.core.text_edits.plan_workspace_edit` says *what* an edit changes; this
module decides *whether* and does the part on disk:

* :func:`file_targets` — the plan's text edits grouped per file (``path_key``), in order;
  file create / rename / delete are refused (not supported yet).
* :func:`prepare_disk_edits` (worker thread) reads every closed file, refuses files whose
  bytes would not survive a decode / encode round trip (a lossy fallback decode, binary
  data) and overlapping edits — all before anything is written. :func:`write_disk_edits`
  (worker thread) then writes them atomically one by one, checking that each file is
  unchanged since it was read; on any failure the files already written get their original
  bytes back (:func:`restore_disk_edits`).

Every failure is an :class:`EditRefused` whose message is meant for the user.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from untitled3000.core.paths import normalize_path, path_key
from untitled3000.core.text_edits import (
    TextEdit,
    TextFileEdit,
    WorkspaceEditPlan,
    apply_text_edits,
)
from untitled3000.core.textfile import (
    TextFormat,
    decode_bytes,
    detect_eol,
    encode_text,
    looks_binary,
    write_bytes_file,
)
from untitled3000.core.uris import uri_to_path

type Origin = Literal["user", "server"]

#: what the user reads when an edit was computed for text that changed since
STALE = "the file changed — run it again"


class EditRefused(Exception):
    """The edit (as a whole) is not applied; ``str(e)`` says why, for the user."""


@dataclass(frozen=True, slots=True)
class FileTarget:
    """One file the edit changes: its ``TextDocumentEdit``\\ s in order (each refers to the
    text the previous one produced) and the document versions they were computed for."""

    path: Path
    key: str  # path_key
    uri: str  # as the edit spells it (first occurrence)
    batches: tuple[tuple[TextEdit, ...], ...]
    versions: tuple[int | None, ...]


def file_targets(plan: WorkspaceEditPlan) -> list[FileTarget]:
    """The plan's text edits per file, first-touch order. Raises :class:`EditRefused`."""
    order: dict[str, tuple[Path, str, list[tuple[TextEdit, ...]], list[int | None]]] = {}
    for op in plan.operations:
        if not isinstance(op, TextFileEdit):
            raise EditRefused("file create / rename / delete is not supported yet")
        try:
            path = normalize_path(uri_to_path(op.uri))
        except ValueError:  # another scheme, or bad percent-encoding
            raise EditRefused(f"unsupported URI {op.uri}") from None
        key = path_key(path)
        entry = order.setdefault(key, (path, op.uri, [], []))
        entry[2].append(op.edits)
        entry[3].append(op.version)
    return [
        FileTarget(path, key, uri, tuple(batches), tuple(versions))
        for key, (path, uri, batches, versions) in order.items()
    ]


@dataclass(frozen=True, slots=True)
class DiskEdit:
    """A closed file's planned write: its bytes before and after, and its stat when read
    (it is written only while unchanged)."""

    path: Path
    original: bytes
    new_data: bytes
    mtime_ns: int
    size: int


def prepare_disk_edits(
    targets: Sequence[FileTarget], *, fallback_encoding: str = "system"
) -> list[DiskEdit]:
    """Worker thread: read and edit every target in memory; nothing is written. Raises
    :class:`EditRefused` for the first file that cannot be edited safely."""
    out: list[DiskEdit] = []
    for t in targets:
        name = t.path.name
        try:
            data = t.path.read_bytes()
            st = t.path.stat()
        except OSError as e:
            raise EditRefused(f"{name}: {e.strerror or e}") from e
        if looks_binary(data):
            raise EditRefused(f"{name}: not a text file")
        text, encoding, bom = decode_bytes(data, fallback_encoding)
        fmt = TextFormat(encoding, bom, detect_eol(text)[0])
        try:
            same = encode_text(text, fmt) == data
        except UnicodeError, LookupError:
            same = False
        if not same:  # a lossy decode: writing it back would damage the file
            raise EditRefused(
                f"{name}: its encoding cannot be written back unchanged — open it in a tab"
            )
        new = text
        try:
            for batch in t.batches:
                new = apply_text_edits(new, batch)
            new_data = encode_text(new, fmt)
        except (ValueError, UnicodeError) as e:
            raise EditRefused(f"{name}: {e}") from e
        out.append(DiskEdit(t.path, data, new_data, st.st_mtime_ns, st.st_size))
    return out


def write_disk_edits(edits: Sequence[DiskEdit]) -> None:
    """Worker thread: write every edit or none — a failure restores the files written
    so far and raises :class:`EditRefused`."""
    done: list[DiskEdit] = []
    try:
        for e in edits:
            st = e.path.stat()
            if (st.st_mtime_ns, st.st_size) != (e.mtime_ns, e.size):
                raise EditRefused(f"{e.path.name}: changed on disk meanwhile — run it again")
            write_bytes_file(e.path, e.new_data)
            done.append(e)
    except (OSError, EditRefused) as exc:
        reason = (
            str(exc) if isinstance(exc, EditRefused) else f"{_name(exc)}: {exc.strerror or exc}"
        )
        failed = restore_disk_edits(done)
        if failed:
            reason += "; could not restore " + ", ".join(str(p) for p in failed)
        elif done:
            reason += " (the files already written were restored)"
        raise EditRefused(reason) from exc


def restore_disk_edits(edits: Sequence[DiskEdit]) -> list[Path]:
    """Worker thread: put the original bytes back; returns the files that failed."""
    failed: list[Path] = []
    for e in reversed(edits):
        try:
            write_bytes_file(e.path, e.original)
        except OSError:
            failed.append(e.path)
    return failed


def _name(exc: OSError) -> str:
    return Path(exc.filename).name if exc.filename else "file"
