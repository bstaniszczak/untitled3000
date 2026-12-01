"""LSP ``TextEdit`` / ``WorkspaceEdit`` → pure edit plans (no I/O, no wx).

Positions are UTF-8 ``(line, byte column)`` (:mod:`untitled3000.core.textpos`); lines are
broken by ``\\n``, ``\\r\\n`` or ``\\r`` as LSP defines them.

Text edits
    :func:`text_edit_from_lsp` accepts ``TextEdit`` and ``AnnotatedTextEdit`` (and, for
    convenience, an ``InsertReplaceEdit``, using its ``insert`` range). Semantics follow the
    spec: all ranges refer to the *original* document, ranges must not overlap
    (:class:`OverlappingEditsError`), positions past a line's end mean the line end, lines past
    the end mean the document end, and edits with the same start position are applied in the
    given order (several inserts at one position keep their order; an insert listed after a
    replacement starting at the same position goes after the replacement's text).

    * :func:`apply_text_edits` — apply to a ``str`` (tests, unsaved buffers, files on disk).
    * :func:`to_replacements` — for the editor: ``(start_byte, end_byte, new_text)`` tuples
      sorted **descending**, so the UI can apply them one by one inside one undo group with
      ``SetTargetRange`` / ``ReplaceTarget`` without re-computing offsets. Takes any
      :class:`~untitled3000.core.textpos.LineLookup` (a :class:`LineIndex` over a text, or an
      adapter over the Scintilla document).

Workspace edits
    :func:`plan_workspace_edit` turns a ``WorkspaceEdit`` into a :class:`WorkspaceEditPlan`:
    an ordered tuple of :class:`TextFileEdit` / :class:`CreateFile` / :class:`RenameFile` /
    :class:`DeleteFile` from ``documentChanges`` (preferred, order preserved) or else from
    ``changes``. Change annotations are kept (:class:`ChangeAnnotation`) but confirmation is
    not implemented. Executing a plan on disk is the UI's job; :func:`apply_plan_in_memory`
    runs it against a ``{uri: text}`` dict (tests, unsaved buffers).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from untitled3000.core.textpos import (
    LineIndex,
    LineLookup,
    Pos,
    Span,
    char_offset,
    span_from_lsp,
)


class OverlappingEditsError(ValueError):
    """Two text edits of one document overlap (forbidden by the LSP spec)."""


class WorkspaceEditError(ValueError):
    """A workspace edit operation cannot be applied (missing file, file exists, ...)."""


# -- text edits ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextEdit:
    range: Span
    new_text: str
    annotation_id: str | None = None


type EditLike = TextEdit | Mapping[str, Any]


def text_edit_from_lsp(d: Mapping[str, Any]) -> TextEdit:
    rng = d.get("range")
    if rng is None and "insert" in d:  # InsertReplaceEdit
        rng = d.get("insert")
    ann = d.get("annotationId")
    return TextEdit(span_from_lsp(rng), str(d.get("newText", "")), ann if ann else None)


def text_edits_from_lsp(edits: Iterable[Mapping[str, Any]] | None) -> tuple[TextEdit, ...]:
    return tuple(text_edit_from_lsp(e) for e in edits or ())


def _coerce(edits: Iterable[EditLike]) -> list[TextEdit]:
    return [e if isinstance(e, TextEdit) else text_edit_from_lsp(e) for e in edits]


def _resolve(offset: Callable[[Pos], int], edits: Iterable[EditLike]) -> list[tuple[int, int, str]]:
    """Absolute ``(start, end, text)`` in application order, overlap-checked."""
    items: list[tuple[int, int, int, str]] = []
    for i, e in enumerate(_coerce(edits)):
        a = offset(e.range.start)
        b = offset(e.range.end)
        if b < a:  # pragma: no cover - Span is normalised; clamping keeps order
            a, b = b, a
        items.append((a, i, b, e.new_text))
    items.sort(key=lambda t: (t[0], t[1]))
    out: list[tuple[int, int, str]] = []
    cursor = -1  # end of the previous edit
    group_start = -1  # start of the previous edit
    for a, _, b, text in items:
        if a < cursor and not (a == b and a == group_start):
            raise OverlappingEditsError(
                f"text edits overlap at byte {a} (previous edit ends at byte {cursor})"
            )
        if a == b and a == group_start and a < cursor:
            # insert listed after a replacement starting here: goes after its text
            prev_a, prev_b, prev_t = out[-1]
            out[-1] = (prev_a, prev_b, prev_t + text)
            continue
        out.append((a, b, text))
        cursor = max(cursor, b)
        group_start = a
    return out


def apply_text_edits(text: str, edits: Iterable[EditLike]) -> str:
    """Apply LSP text edits (UTF-8 positions on ``text``) and return the new text."""
    lines = LineIndex(text)
    data = lines.data
    resolved = _resolve(lines.offset, edits)
    parts: list[bytes] = []
    pos = 0
    for a, b, new in resolved:
        parts.append(data[pos:a])
        parts.append(new.encode("utf-8"))
        pos = max(pos, b)
    parts.append(data[pos:])
    return b"".join(parts).decode("utf-8")


def to_replacements(lines: LineLookup, edits: Iterable[EditLike]) -> list[tuple[int, int, str]]:
    """``(start_byte, end_byte, new_text)`` sorted descending (apply in list order)."""
    # descending order keeps the offsets of earlier edits valid while later ones are applied;
    # same-start edits come out reversed, which yields the given order when applied in turn
    return _resolve(lambda p: char_offset(lines, p), edits)[::-1]


# -- workspace edits -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChangeAnnotation:
    label: str
    needs_confirmation: bool = False
    description: str = ""


@dataclass(frozen=True, slots=True)
class TextFileEdit:
    uri: str
    edits: tuple[TextEdit, ...]
    version: int | None = None  # document version the edits were computed for (None = any)


@dataclass(frozen=True, slots=True)
class CreateFile:
    uri: str
    overwrite: bool = False
    ignore_if_exists: bool = False
    annotation_id: str | None = None


@dataclass(frozen=True, slots=True)
class RenameFile:
    old_uri: str
    new_uri: str
    overwrite: bool = False
    ignore_if_exists: bool = False
    annotation_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeleteFile:
    uri: str
    recursive: bool = False
    ignore_if_not_exists: bool = False
    annotation_id: str | None = None


type FileOperation = TextFileEdit | CreateFile | RenameFile | DeleteFile


@dataclass(frozen=True, slots=True)
class WorkspaceEditPlan:
    operations: tuple[FileOperation, ...] = ()
    annotations: Mapping[str, ChangeAnnotation] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.operations

    def uris(self) -> list[str]:
        """Every URI the plan touches, in first-touch order (rename: old then new)."""
        seen: dict[str, None] = {}
        for op in self.operations:
            if isinstance(op, RenameFile):
                seen.setdefault(op.old_uri)
                seen.setdefault(op.new_uri)
            else:
                seen.setdefault(op.uri)
        return list(seen)

    def text_edit_count(self) -> int:
        return sum(len(op.edits) for op in self.operations if isinstance(op, TextFileEdit))


def _opt(d: Mapping[str, Any], key: str) -> bool:
    opts = d.get("options") or {}
    return bool(opts.get(key, False))


def _ann(d: Mapping[str, Any]) -> str | None:
    a = d.get("annotationId")
    return str(a) if a else None


def plan_workspace_edit(we: Mapping[str, Any] | None) -> WorkspaceEditPlan:
    """LSP ``WorkspaceEdit`` → :class:`WorkspaceEditPlan` (pure; nothing is applied)."""
    if not we:
        return WorkspaceEditPlan()
    ops: list[FileOperation] = []
    doc_changes: Sequence[Mapping[str, Any]] | None = we.get("documentChanges")
    if doc_changes is not None:
        for ch in doc_changes:
            kind = ch.get("kind")
            if kind == "create":
                ops.append(
                    CreateFile(
                        str(ch["uri"]),
                        _opt(ch, "overwrite"),
                        _opt(ch, "ignoreIfExists"),
                        _ann(ch),
                    )
                )
            elif kind == "rename":
                ops.append(
                    RenameFile(
                        str(ch["oldUri"]),
                        str(ch["newUri"]),
                        _opt(ch, "overwrite"),
                        _opt(ch, "ignoreIfExists"),
                        _ann(ch),
                    )
                )
            elif kind == "delete":
                ops.append(
                    DeleteFile(
                        str(ch["uri"]),
                        _opt(ch, "recursive"),
                        _opt(ch, "ignoreIfNotExists"),
                        _ann(ch),
                    )
                )
            else:  # TextDocumentEdit
                td = ch.get("textDocument") or {}
                ver = td.get("version")
                ops.append(
                    TextFileEdit(
                        str(td.get("uri", "")),
                        text_edits_from_lsp(ch.get("edits")),
                        int(ver) if isinstance(ver, int) else None,
                    )
                )
    else:
        for uri, edits in (we.get("changes") or {}).items():
            ops.append(TextFileEdit(str(uri), text_edits_from_lsp(edits)))
    anns: dict[str, ChangeAnnotation] = {}
    for aid, a in (we.get("changeAnnotations") or {}).items():
        anns[str(aid)] = ChangeAnnotation(
            str(a.get("label", "")),
            bool(a.get("needsConfirmation", False)),
            str(a.get("description", "")),
        )
    return WorkspaceEditPlan(tuple(ops), anns)


def apply_plan_in_memory(plan: WorkspaceEditPlan, texts: Mapping[str, str]) -> dict[str, str]:
    """Run ``plan`` against ``{uri: text}`` and return the new mapping (input untouched).

    Follows the spec's file-operation options: ``overwrite`` wins over ``ignoreIfExists``;
    a recursive delete removes every URI below ``uri + "/"``. URIs are compared as given.
    Raises :class:`WorkspaceEditError` (or :class:`OverlappingEditsError`) on failure; the
    caller's mapping is never partially modified.
    """
    out = dict(texts)
    for op in plan.operations:
        if isinstance(op, TextFileEdit):
            if op.uri not in out:
                raise WorkspaceEditError(f"edit of unknown document: {op.uri}")
            out[op.uri] = apply_text_edits(out[op.uri], op.edits)
        elif isinstance(op, CreateFile):
            if op.uri in out and not op.overwrite:
                if op.ignore_if_exists:
                    continue
                raise WorkspaceEditError(f"file exists: {op.uri}")
            out[op.uri] = ""
        elif isinstance(op, RenameFile):
            if op.old_uri not in out:
                raise WorkspaceEditError(f"rename of unknown file: {op.old_uri}")
            if op.new_uri in out and not op.overwrite:
                if op.ignore_if_exists:
                    continue
                raise WorkspaceEditError(f"rename target exists: {op.new_uri}")
            out[op.new_uri] = out.pop(op.old_uri)
        else:
            prefix = op.uri.rstrip("/") + "/"
            below = [u for u in out if u.startswith(prefix)]
            if below and not op.recursive:
                raise WorkspaceEditError(f"folder not empty: {op.uri}")
            if op.uri not in out and not below:
                if op.ignore_if_not_exists:
                    continue
                raise WorkspaceEditError(f"delete of unknown file: {op.uri}")
            out.pop(op.uri, None)
            for u in below:
                del out[u]
    return out
