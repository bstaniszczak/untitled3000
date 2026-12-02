"""What a multi-file workspace edit would change, for the "Edit Preview" pane (no wx, no I/O).

The caller reads every target's current text (open tab or closed file) and hands it in;
:func:`build_previews` applies the edits in memory (the same
:func:`~untitled3000.core.workspace_edit.apply_target` a closed file's write uses, so what is
shown is what is written) and computes per file:

* the new text and a :class:`~untitled3000.core.diffdoc.DiffDocument` (3 context lines);
* the **first change** — one ``-`` / ``+`` row pair with its word spans
  (:mod:`untitled3000.core.intraline`, UTF-16 offsets) — the pane's collapsed line;
* the number of changed lines and ``expandable`` (more than one: the pane can expand the
  file in place to the whole diff);
* a **fingerprint** of the text the preview was built from, so Apply can tell that a file
  changed since.

Only text edits reach this module: ``file_targets`` refuses resource operations (create /
rename / delete) before any preview is built.

Edit positions are UTF-8 byte columns, as everywhere in ``core`` (the LSP layer converts
them; the same as a closed file's write).

:func:`select` limits the plan to the files the user left checked; :func:`to_wire` is the
JSON form of the list for the page (the diff rows of a file only when it is expanded).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from untitled3000.core import intraline
from untitled3000.core.diffdoc import DiffDocument, Row, from_texts
from untitled3000.core.text_edits import TextFileEdit, WorkspaceEditPlan
from untitled3000.core.textfile import content_hash
from untitled3000.core.workspace_edit import EditRefused, FileTarget, apply_target, uri_key

#: Context lines around every hunk of a file's diff.
CONTEXT = 3


@dataclass(frozen=True, slots=True)
class ChangeSide:
    """One side of a changed line: 1-based line number, its text (no EOL) and the changed
    word spans (UTF-16 offsets; empty when the line is wholly new / removed / too different)."""

    line: int
    text: str
    spans: tuple[intraline.Span, ...] = ()


@dataclass(frozen=True, slots=True)
class FirstChange:
    """The first changed line: ``old`` is None for a pure insertion, ``new`` None for a
    pure deletion."""

    old: ChangeSide | None
    new: ChangeSide | None
    eol_changed: bool = False  # the pair differs only in the line ending (CRLF <-> LF)
    no_eol: bool = False  # a side has no line break at the end of the file


@dataclass(frozen=True, slots=True)
class FilePreview:
    key: str  # path_key
    path: Path
    old_text: str
    new_text: str
    fingerprint: str  # of ``old_text``
    diff: DiffDocument
    first: FirstChange | None  # None: the edit does not change this file
    changed_lines: int

    @property
    def expandable(self) -> bool:
        """More than one changed line: the pane can expand the file to its whole diff."""
        return self.changed_lines > 1


def fingerprint(text: str) -> str:
    """A short hex digest of ``text`` (what a preview was built from)."""
    return content_hash(text.encode("utf-8", "surrogatepass")).hex()


def build_previews(
    targets: Sequence[FileTarget], texts: Mapping[str, str], *, context: int = CONTEXT
) -> list[FilePreview]:
    """One :class:`FilePreview` per target, in order. ``texts``: ``path_key`` → the file's
    current text. Raises :class:`~untitled3000.core.workspace_edit.EditRefused` for a file
    whose edits cannot be applied (overlapping) or whose text is missing."""
    out: list[FilePreview] = []
    for t in targets:
        old = texts.get(t.key)
        if old is None:
            raise EditRefused(f"{t.path.name}: its text is not available")
        try:
            new = apply_target(old, t)
        except ValueError as e:
            raise EditRefused(f"{t.path.name}: {e}") from e
        doc = from_texts(old, new, context=context)
        first, count = _summarize(doc)
        out.append(FilePreview(t.key, t.path, old, new, fingerprint(old), doc, first, count))
    return out


def _summarize(doc: DiffDocument) -> tuple[FirstChange | None, int]:
    rows = doc.rows
    first: FirstChange | None = None
    count = 0
    for left, right in doc.split:
        a = rows[left] if left >= 0 else None
        b = rows[right] if right >= 0 and right != left else None
        if not _changed(a) and not _changed(b):
            continue
        count += 1
        if first is None:
            first = _first_change(a, b)
    return first, count


def _changed(r: Row | None) -> bool:
    return r is not None and r.kind in ("-", "+")


def _first_change(a: Row | None, b: Row | None) -> FirstChange:
    old = a if a is not None and a.kind == "-" else None
    new = b if b is not None and b.kind == "+" else None
    spans_a: list[intraline.Span] = []
    spans_b: list[intraline.Span] = []
    if old is not None and new is not None and not old.eol_changed:
        spans_a, spans_b = intraline.changes(old.text, new.text)
    return FirstChange(
        ChangeSide(old.old or 0, old.text, tuple(spans_a)) if old is not None else None,
        ChangeSide(new.new or 0, new.text, tuple(spans_b)) if new is not None else None,
        eol_changed=any(r.eol_changed for r in (old, new) if r is not None),
        no_eol=any(r.no_eol for r in (old, new) if r is not None),
    )


def select(plan: WorkspaceEditPlan, keys: Collection[str]) -> WorkspaceEditPlan:
    """``plan`` limited to the files whose ``path_key`` is in ``keys`` (the checked ones);
    the other files are not touched. Other operations are kept (they are refused later).
    Raises :class:`~untitled3000.core.workspace_edit.EditRefused` for a bad URI."""
    wanted = set(keys)
    ops = tuple(
        op
        for op in plan.operations
        if not isinstance(op, TextFileEdit) or uri_key(op.uri)[1] in wanted
    )
    return WorkspaceEditPlan(ops, plan.annotations)


def _side_wire(s: ChangeSide | None) -> dict[str, Any] | None:
    if s is None:
        return None
    return {"line": s.line, "text": s.text, "spans": [list(x) for x in s.spans]}


def _rel(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return str(path.relative_to(root))
        except ValueError:
            pass
    return str(path)


def to_wire(
    previews: Sequence[FilePreview],
    root: Path | None = None,
    *,
    expanded: Collection[str] = (),
) -> list[dict[str, Any]]:
    """JSON-able list for the page, one entry per file: ``key``, ``path`` (relative to
    ``root`` when inside it), ``first`` (``{"old": side | None, "new": side | None, "eolChanged",
    "noEol"}`` or None), ``count``, ``expandable`` and — only for keys in ``expanded`` — ``diff``
    (:meth:`DiffDocument.to_wire`)."""
    out: list[dict[str, Any]] = []
    for p in previews:
        entry: dict[str, Any] = {
            "key": p.key,
            "path": _rel(p.path, root),
            "first": (
                None
                if p.first is None
                else {
                    "old": _side_wire(p.first.old),
                    "new": _side_wire(p.first.new),
                    "eolChanged": p.first.eol_changed,
                    "noEol": p.first.no_eol,
                }
            ),
            "count": p.changed_lines,
            "expandable": p.expandable,
        }
        if p.key in expanded:
            entry["diff"] = p.diff.to_wire()
        out.append(entry)
    return out
