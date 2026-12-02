"""The state of one open "Edit Preview" (no wx, no I/O): what is checked / expanded, the
messages to and from the page, and the stale notice.

The pane (``ui/lsp/edit_preview.py``) owns the web page and the window; this module is its
logic so it can be tested without either:

* :class:`PreviewSession` — the previews of a multi-file edit plus the user's choices
  (``checked``: every file at the start; ``expanded``: files shown as a whole diff),
  :meth:`~PreviewSession.state_wire` (the one host → page message: title, summary, the
  files, the check marks, the partial-edit warning, the stale notice) and
  :meth:`~PreviewSession.handle` (a validated page command → what the host must do);
* :func:`parse_command` — validation of everything the page sends: a dict with a known
  ``type`` and well-formed fields, else None (the host logs and ignores it);
* :class:`PreviewRequest` — what ``ui/lsp/edits.py`` hands the pane: the previews, the
  callbacks for Apply / Cancel and the optional "run it again".

Page → host messages (``u3k.post``): ``toggle {key, checked}``, ``expand {key, open}``,
``select {all}``, ``open {key, side, line}``, ``apply``, ``cancel``, ``refresh``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.edit_preview import FilePreview, to_wire
from untitled3000.core.text_edits import WorkspaceEditPlan
from untitled3000.core.workspace_edit import FileTarget, Origin

MAX_KEY = 4096
MAX_LINE = 100_000_000

#: shown while some file is unchecked
PARTIAL_WARNING = "A partial rename may leave the code broken"

type Side = Literal["old", "new"]


@dataclass(frozen=True, slots=True)
class Command:
    """A validated message from the page."""

    kind: Literal["toggle", "expand", "select", "open", "apply", "cancel", "refresh"]
    key: str = ""
    flag: bool = False  # toggle: checked; expand: open; select: all
    side: Side = "new"
    line: int = 0


@dataclass(frozen=True, slots=True)
class OpenAt:
    """Host action: open ``path`` at 1-based ``line`` (of the file as it is now)."""

    path: Path
    line: int


type Outcome = Literal["apply", "cancel", "refresh"] | OpenAt | None


def _flag(data: Mapping[str, Any], name: str) -> bool | None:
    v = data.get(name)
    return v if isinstance(v, bool) else None


def _key(data: Mapping[str, Any]) -> str | None:
    v = data.get("key")
    return v if isinstance(v, str) and 0 < len(v) <= MAX_KEY else None


def parse_command(data: Any) -> Command | None:
    """The page's message as a :class:`Command`, or None when it is not a well-formed one
    (not a dict, unknown ``type``, a wrong field type, a line out of range)."""
    if not isinstance(data, Mapping):
        return None
    kind = data.get("type")
    if kind in ("apply", "cancel", "refresh"):
        return Command(kind)
    if kind == "select":
        all_ = _flag(data, "all")
        return None if all_ is None else Command("select", flag=all_)
    key = _key(data)
    if key is None:
        return None
    if kind == "toggle":
        on = _flag(data, "checked")
        return None if on is None else Command("toggle", key, on)
    if kind == "expand":
        on = _flag(data, "open")
        return None if on is None else Command("expand", key, on)
    if kind == "open":
        side, line = data.get("side"), data.get("line")
        if side not in ("old", "new") or isinstance(line, bool) or not isinstance(line, int):
            return None
        if not 0 <= line <= MAX_LINE:
            return None
        return Command("open", key, side=side, line=line)
    return None


@dataclass(eq=False)
class PreviewRequest:
    """One multi-file edit waiting for the user's decision (built by ``ui/lsp/edits.py``).

    ``apply(keys)`` runs the edit limited to the checked files (it checks freshness itself
    and may answer by :meth:`PreviewSession.mark_stale`); ``cancel(reason)`` answers "not
    applied"; ``rerun`` (user-started edits) asks the language server again."""

    title: str
    plan: WorkspaceEditPlan
    targets: tuple[FileTarget, ...]
    previews: tuple[FilePreview, ...]
    root: Path | None
    origin: Origin
    apply: Callable[[frozenset[str]], None]
    cancel: Callable[[str], None]
    rerun: Callable[[], None] | None = None
    server: str | None = None  # the language server that asked (``workspace/applyEdit``)
    notes: tuple[str, ...] = ()  # labels of the annotations that ask for confirmation
    project: Path | None = None  # the window's project when the preview was built
    committed: bool = False  # Apply passed its checks and is writing: no more Cancel


def plural(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"


@dataclass(eq=False)
class PreviewSession:
    request: PreviewRequest
    checked: set[str] = field(init=False)
    expanded: set[str] = field(default_factory=set)
    stale: str | None = None
    busy: bool = False  # Apply is being checked / applied: no more commands

    def __post_init__(self) -> None:
        self.checked = {p.key for p in self.request.previews}

    @property
    def previews(self) -> tuple[FilePreview, ...]:
        return self.request.previews

    @property
    def keys(self) -> set[str]:
        return {p.key for p in self.request.previews}

    def summary(self) -> str:
        changes = sum(p.changed_lines for p in self.previews)
        return f"{plural(len(self.previews), 'file')}, {plural(changes, 'change')}"

    def selected(self) -> frozenset[str]:
        return frozenset(self.checked)

    def can_apply(self) -> bool:
        return bool(self.checked) and self.stale is None and not self.busy

    def mark_stale(self, message: str) -> None:
        """Apply found a file that changed since the preview: nothing was changed."""
        self.stale = message
        self.busy = False

    def state_wire(self) -> dict[str, Any]:
        """The host → page message ``{"type": "state", …}`` (JSON-able)."""
        r = self.request
        return {
            "type": "state",
            "title": r.title,
            "notes": list(r.notes),
            "summary": self.summary(),
            "files": to_wire(self.previews, r.root, expanded=self.expanded),
            "checked": sorted(self.checked),
            "warning": PARTIAL_WARNING if self.checked != self.keys else "",
            "stale": self.stale or "",
            "canApply": self.can_apply(),
            "canRefresh": self.stale is not None,
            "busy": self.busy,
        }

    def handle(self, cmd: Command) -> Outcome:
        """Apply a page command to the state; the return value is what the host must do
        (``"apply"`` / ``"cancel"`` / ``"refresh"``, or :class:`OpenAt`), else None. While
        :attr:`busy` only Cancel counts."""
        if self.busy and cmd.kind != "cancel":
            return None
        if cmd.kind == "cancel":
            return "cancel"
        if cmd.kind == "apply":
            return "apply" if self.can_apply() else None
        if cmd.kind == "refresh":
            return "refresh" if self.stale is not None else None
        if cmd.kind == "select":
            self.checked = self.keys if cmd.flag else set()
            return None
        if cmd.key not in self.keys:
            return None  # a key the preview does not have
        if cmd.kind == "toggle":
            (self.checked.add if cmd.flag else self.checked.discard)(cmd.key)
        elif cmd.kind == "expand":
            preview = next(p for p in self.previews if p.key == cmd.key)
            if cmd.flag and preview.expandable:
                self.expanded.add(cmd.key)
            else:
                self.expanded.discard(cmd.key)
        elif cmd.kind == "open":
            preview = next(p for p in self.previews if p.key == cmd.key)
            return OpenAt(preview.path, old_line(preview, cmd.side, cmd.line))
        return None


def old_line(preview: FilePreview, side: Side, line: int) -> int:
    """The line of the file as it is *now* (old text) for a click on ``line`` of ``side``:
    a new-side line maps to the nearest old line at or before it."""
    doc = preview.diff
    if side == "old":
        return max(1, line)
    row = doc.row_of("new", line)
    if row is None:
        return max(1, line)
    for i in range(row, -1, -1):
        old = doc.rows[i].old
        if old is not None:
            return old
    return 1
