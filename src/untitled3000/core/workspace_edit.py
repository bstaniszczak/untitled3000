"""Applying a language server's ``WorkspaceEdit`` safely (no wx; the UI drives it).

:func:`~untitled3000.core.text_edits.plan_workspace_edit` says *what* an edit changes; this
module decides *whether* and does the part on disk:

* :func:`file_targets` — the plan's text edits grouped per file (``path_key``), in order;
  file create / rename / delete are refused (not supported yet).
* :func:`refusal` — the policy. A file that is not open in a tab is written on disk only
  inside the project root; an edit the *server* started (``workspace/applyEdit``) writes
  on disk only when the project folder is trusted. Files open in tabs are edited there
  (one undo step each), wherever they are.
* :func:`needs_confirmation` — ask first: a server-started edit of several files, and any
  edit whose change annotations say ``needsConfirmation``.
* :func:`prepare_disk_edits` (worker thread) reads every closed file, refuses files whose
  bytes would not survive a decode / encode round trip (a lossy fallback decode, binary
  data), symlinks leading out of the project, and overlapping edits — all before anything
  is written. :func:`write_disk_edits` (worker thread) then writes them atomically one by
  one, checking that each file is unchanged since it was read; on any failure the files
  already written get their original bytes back (:func:`restore_disk_edits`).

Every failure is an :class:`EditRefused` whose message is meant for the user.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from untitled3000.core.paths import is_inside, normalize_path, path_key
from untitled3000.core.text_edits import (
    TextEdit,
    TextFileEdit,
    WorkspaceEditPlan,
    apply_text_edits,
)
from untitled3000.core.textfile import (
    TextFormat,
    content_hash,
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

#: the failure when the user says no (Cancel in the Edit Preview, a declined dialog)
DECLINED = "declined by the user"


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


def uri_key(uri: str) -> tuple[Path, str]:
    """``(path, path_key)`` of an edit's file URI. Raises :class:`EditRefused`."""
    try:
        path = normalize_path(uri_to_path(uri))
    except ValueError:  # another scheme, or bad percent-encoding
        raise EditRefused(f"unsupported URI {uri}") from None
    return path, path_key(path)


def apply_target(text: str, target: FileTarget) -> str:
    """``text`` with all of ``target``'s edits applied, batch after batch (each batch refers
    to the text the previous one produced; positions are UTF-8, see ``text_edits``). The one
    implementation behind a closed file's write and the edit preview. Raises
    :class:`ValueError` (overlapping edits)."""
    for batch in target.batches:
        text = apply_text_edits(text, batch)
    return text


def file_targets(plan: WorkspaceEditPlan) -> list[FileTarget]:
    """The plan's text edits per file, first-touch order. Raises :class:`EditRefused`."""
    order: dict[str, tuple[Path, str, list[tuple[TextEdit, ...]], list[int | None]]] = {}
    for op in plan.operations:
        if not isinstance(op, TextFileEdit):
            raise EditRefused("file create / rename / delete is not supported yet")
        path, key = uri_key(op.uri)
        entry = order.setdefault(key, (path, op.uri, [], []))
        entry[2].append(op.edits)
        entry[3].append(op.version)
    return [
        FileTarget(path, key, uri, tuple(batches), tuple(versions))
        for key, (path, uri, batches, versions) in order.items()
    ]


def refusal(
    targets: Sequence[FileTarget],
    open_keys: Iterable[str],
    root: Path | None,
    *,
    origin: Origin,
    trusted: bool,
) -> str | None:
    """Why the edit must not be applied (None: it may). ``open_keys``: ``path_key``\\ s of
    the files open in tabs (edited there, undoable)."""
    open_set = set(open_keys)
    closed = [t for t in targets if t.key not in open_set]
    if not closed:
        return None
    outside = [t for t in closed if root is None or not is_inside(t.path, root)]
    if outside:
        names = ", ".join(str(t.path) for t in outside[:3])
        more = f" and {len(outside) - 3} more" if len(outside) > 3 else ""
        return f"it would change files outside the project that are not open: {names}{more}"
    if origin == "server" and not trusted:
        return (
            "the project folder is not trusted: a language server may not change files "
            "on disk (open them in tabs, or trust the folder)"
        )
    return None


def needs_confirmation(
    plan: WorkspaceEditPlan, targets: Sequence[FileTarget], origin: Origin
) -> bool:
    """An edit of several files (a rename or code action the user started, or one the
    server started), or any edit with an annotation that asks for confirmation."""
    del origin  # every edit of several files asks, whoever started it
    if any(a.needs_confirmation for a in plan.annotations.values()):
        return True
    return len(targets) > 1


@dataclass(frozen=True, slots=True)
class DiskEdit:
    """A closed file's planned write: its bytes before and after, and its stat when read
    (it is written only while unchanged)."""

    path: Path
    original: bytes
    new_data: bytes
    mtime_ns: int
    size: int
    #: ``content_hash`` the file's bytes must have right before the write (None: only the
    #: stat is checked); the write is refused otherwise
    expected_hash: bytes | None = None


@dataclass(frozen=True, slots=True)
class ClosedText:
    """A closed file as the preview read it: its decoded text, a hash of its bytes and its
    stat — :func:`closed_unchanged` says later whether it is still that."""

    path: Path
    text: str
    digest: bytes
    mtime_ns: int
    size: int


def _read_closed(
    t: FileTarget, real_root: Path, fallback_encoding: str
) -> tuple[bytes, os.stat_result, str, TextFormat]:
    """Read one closed target safely: ``(bytes, stat, text, format)``. Raises
    :class:`EditRefused` (a link out of the project, unreadable, binary, an encoding that
    would not survive writing the text back)."""
    name = t.path.name
    if not is_inside(_real(t.path), real_root):
        raise EditRefused(f"{name}: leads outside the project (a link) — not changed")
    try:
        st = t.path.stat()  # before the read: a write in between shows as a newer mtime later
        data = t.path.read_bytes()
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
    return data, st, text, fmt


def prepare_disk_edits(
    targets: Sequence[FileTarget],
    root: Path,
    *,
    fallback_encoding: str = "system",
    expected: Mapping[str, bytes] | None = None,
) -> list[DiskEdit]:
    """Worker thread: read and edit every target in memory; nothing is written. Raises
    :class:`EditRefused` for the first file that cannot be edited safely.

    ``expected``: ``path_key`` → the ``content_hash`` of the bytes a preview was built from
    (:attr:`ClosedText.digest`); a file whose bytes hash differently now is refused with
    :data:`STALE` — the bytes written are exactly the ones that were shown."""
    real_root = _real(root)
    out: list[DiskEdit] = []
    for t in targets:
        data, st, text, fmt = _read_closed(t, real_root, fallback_encoding)
        want = expected.get(t.key) if expected is not None else None
        if want is not None and content_hash(data) != want:
            raise EditRefused(f"{t.path.name}: {STALE}")
        try:
            new_data = encode_text(apply_target(text, t), fmt)
        except (ValueError, UnicodeError) as e:
            raise EditRefused(f"{t.path.name}: {e}") from e
        out.append(DiskEdit(t.path, data, new_data, st.st_mtime_ns, st.st_size, content_hash(data)))
    return out


def read_closed_texts(
    targets: Sequence[FileTarget], root: Path, *, fallback_encoding: str = "system"
) -> dict[str, ClosedText]:
    """Worker thread: the text of every (closed) target for the edit preview, ``path_key``
    → :class:`ClosedText`, with the same safety checks as :func:`prepare_disk_edits`."""
    real_root = _real(root)
    out: dict[str, ClosedText] = {}
    for t in targets:
        data, st, text, _fmt = _read_closed(t, real_root, fallback_encoding)
        out[t.key] = ClosedText(t.path, text, content_hash(data), st.st_mtime_ns, st.st_size)
    return out


def closed_unchanged(snap: ClosedText) -> bool:
    """Worker thread: the file still has the bytes ``snap`` was read from. Same size and
    mtime: yes; otherwise its bytes are hashed (a touch is not a change)."""
    try:
        st = snap.path.stat()
        if (st.st_mtime_ns, st.st_size) == (snap.mtime_ns, snap.size):
            return True
        if st.st_size != snap.size:
            return False
        return content_hash(snap.path.read_bytes()) == snap.digest
    except OSError:
        return False


def write_disk_edits(edits: Sequence[DiskEdit]) -> None:
    """Worker thread: write every edit or none — a failure restores the files written
    so far and raises :class:`EditRefused`."""
    done: list[DiskEdit] = []
    try:
        for e in edits:
            st = e.path.stat()
            if (st.st_mtime_ns, st.st_size) != (e.mtime_ns, e.size):
                raise EditRefused(f"{e.path.name}: changed on disk meanwhile — run it again")
            if e.expected_hash is not None and content_hash(e.path.read_bytes()) != e.expected_hash:
                raise EditRefused(f"{e.path.name}: changed on disk meanwhile — run it again")
            write_bytes_file(e.path, e.new_data)
            done.append(e)
    except (OSError, EditRefused) as exc:
        reason = (
            str(exc) if isinstance(exc, EditRefused) else f"{_name(exc)}: {exc.strerror or exc}"
        )
        report = restore_disk_edits(done)
        if report:
            reason += "; " + report.describe()
        elif done:
            reason += " (the files already written were restored)"
        raise EditRefused(reason) from exc


@dataclass(frozen=True, slots=True)
class RestoreReport:
    """What :func:`restore_disk_edits` could not put back: ``failed`` — an I/O error (the file
    vanished, no permission); ``changed`` — someone else changed it since it was written, so
    it was left as it is."""

    failed: tuple[Path, ...] = ()
    changed: tuple[Path, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.failed or self.changed)

    def describe(self) -> str:
        """The user's wording: each kind of problem with its own sentence."""
        parts: list[str] = []
        if self.failed:
            parts.append("could not restore " + ", ".join(p.name for p in self.failed))
        if self.changed:
            parts.append(
                "left as they are, changed by someone else since: "
                + ", ".join(p.name for p in self.changed)
            )
        return "; ".join(parts)


def restore_disk_edits(edits: Sequence[DiskEdit]) -> RestoreReport:
    """Worker thread: put the original bytes back — into a file that still holds the bytes
    :func:`write_disk_edits` wrote; a file someone changed since is left as it is
    (``changed``), a file that cannot be read or written is ``failed``."""
    failed: list[Path] = []
    changed: list[Path] = []
    for e in reversed(edits):
        try:
            if content_hash(e.path.read_bytes()) != content_hash(e.new_data):
                changed.append(e.path)  # not ours any more: never overwrite it
                continue
            write_bytes_file(e.path, e.original)
        except OSError:
            failed.append(e.path)
    return RestoreReport(tuple(failed), tuple(changed))


def _real(path: Path) -> Path:
    try:
        return Path(os.path.realpath(path))
    except OSError, ValueError:
        return path


def _name(exc: OSError) -> str:
    return Path(exc.filename).name if exc.filename else "file"
