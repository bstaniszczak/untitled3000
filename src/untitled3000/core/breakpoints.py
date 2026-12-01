"""Breakpoint models (pure): line breakpoints, logpoints, function and exception breakpoints.

* :class:`Breakpoint` — a source breakpoint at a **0-based** line (the editor's numbering; the
  debugger service converts to DAP's 1-based lines). A non-empty ``log_message`` makes it a
  logpoint, ``condition`` / ``hit_condition`` make it conditional. ``verified`` /
  ``actual_line`` / ``message`` / ``adapter_id`` are the state of the current debug session
  (not persisted): the adapter may bind the breakpoint to another line (``actual_line``).
* :class:`BreakpointStore` — all breakpoints of one project, plus function breakpoints and the
  user's exception filter choices. Not thread-safe: the UI owns it on the GUI thread and hands
  snapshots (frozen dataclasses) to the debug manager. JSON-able through :meth:`to_json` /
  :meth:`from_json` (kept in the project session).

Paths are compared with :func:`~untitled3000.core.paths.path_key` (case-insensitive on
Windows); the spelling of the first breakpoint added for a file is kept.
"""

from __future__ import annotations

import dataclasses
import itertools
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard

from untitled3000.core.paths import normalize_path, path_key

type BreakpointKind = Literal["line", "conditional", "hit_count", "logpoint"]


@dataclass(frozen=True, slots=True)
class Breakpoint:
    id: int  # local id, unique within its store (stable while the editor runs)
    path: str
    line: int  # 0-based line where the user set it
    condition: str = ""
    hit_condition: str = ""  # e.g. "5" (the 5th hit), ">= 3" (adapter syntax)
    log_message: str = ""  # non-empty: logpoint ("x = {x}"), the debuggee does not stop
    enabled: bool = True
    # -- state of the current debug session (not persisted) --
    verified: bool = False
    actual_line: int | None = None  # 0-based line the adapter bound it to (None: unknown)
    message: str = ""  # adapter's reason when not verified (or other info)
    adapter_id: int | None = None

    @property
    def kind(self) -> BreakpointKind:
        if self.log_message:
            return "logpoint"
        if self.condition:
            return "conditional"
        if self.hit_condition:
            return "hit_count"
        return "line"

    @property
    def display_line(self) -> int:
        """Where to draw it: the adapter's line once verified, else the user's line."""
        if self.verified and self.actual_line is not None:
            return self.actual_line
        return self.line

    def unverified(self) -> Breakpoint:
        return dataclasses.replace(
            self, verified=False, actual_line=None, message="", adapter_id=None
        )

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"path": self.path, "line": self.line}
        if self.condition:
            out["condition"] = self.condition
        if self.hit_condition:
            out["hit_condition"] = self.hit_condition
        if self.log_message:
            out["log_message"] = self.log_message
        if not self.enabled:
            out["enabled"] = False
        return out


@dataclass(frozen=True, slots=True)
class FunctionBreakpoint:
    name: str  # function name as the adapter understands it (debugpy: "module.func" / "func")
    condition: str = ""
    hit_condition: str = ""
    enabled: bool = True

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name}
        if self.condition:
            out["condition"] = self.condition
        if self.hit_condition:
            out["hit_condition"] = self.hit_condition
        if not self.enabled:
            out["enabled"] = False
        return out


@dataclass(frozen=True, slots=True)
class BreakpointStatus:
    """What the adapter said about one of our breakpoints (``setBreakpoints`` response or a
    ``breakpoint`` event), already in editor terms (0-based ``line``)."""

    id: int  # our Breakpoint.id
    verified: bool
    line: int | None = None
    message: str = ""
    adapter_id: int | None = None


class BreakpointStore:
    """Breakpoints of one project (see the module docstring)."""

    def __init__(self) -> None:
        self._by_id: dict[int, Breakpoint] = {}
        self._ids = itertools.count(1)
        self.function_breakpoints: list[FunctionBreakpoint] = []
        # User choices for the adapter's exception filters (filter id → on/off); a filter
        # missing here uses the adapter's default.
        self.exception_filters: dict[str, bool] = {}
        self.exception_conditions: dict[str, str] = {}  # filter id → condition (if supported)
        self.revision = 0  # bumped by every change

    # -- queries ---------------------------------------------------------------------------
    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, bp_id: int) -> Breakpoint | None:
        return self._by_id.get(bp_id)

    def all(self) -> list[Breakpoint]:
        return sorted(self._by_id.values(), key=lambda b: (path_key(b.path), b.line, b.id))

    def for_path(self, path: str) -> list[Breakpoint]:
        key = path_key(path)
        return sorted(
            (b for b in self._by_id.values() if path_key(b.path) == key),
            key=lambda b: (b.line, b.id),
        )

    def paths(self) -> list[str]:
        seen: dict[str, str] = {}
        for b in self.all():
            seen.setdefault(path_key(b.path), b.path)
        return list(seen.values())

    def at(self, path: str, line: int) -> Breakpoint | None:
        """The breakpoint drawn at ``line`` (its display line), else one set at ``line``."""
        bps = self.for_path(path)
        for b in bps:
            if b.display_line == line:
                return b
        for b in bps:
            if b.line == line:
                return b
        return None

    def snapshot(self) -> dict[str, tuple[Breakpoint, ...]]:
        """All breakpoints by file (the path spelling of the store) — immutable."""
        out: dict[str, list[Breakpoint]] = {}
        spelling: dict[str, str] = {}
        for b in self.all():
            k = path_key(b.path)
            spelling.setdefault(k, b.path)
            out.setdefault(spelling[k], []).append(b)
        return {p: tuple(v) for p, v in out.items()}

    # -- changes ---------------------------------------------------------------------------
    def add(
        self,
        path: str,
        line: int,
        *,
        condition: str = "",
        hit_condition: str = "",
        log_message: str = "",
        enabled: bool = True,
    ) -> Breakpoint:
        """Add a breakpoint; if one is already at ``line`` it is updated instead."""
        existing = self.at(path, line)
        if existing is not None:
            return self.update(
                existing.id,
                condition=condition,
                hit_condition=hit_condition,
                log_message=log_message,
                enabled=enabled,
            )
        bp = Breakpoint(
            next(self._ids),
            self._spelling(path),
            max(0, line),
            condition=condition,
            hit_condition=hit_condition,
            log_message=log_message,
            enabled=enabled,
        )
        self._by_id[bp.id] = bp
        self._changed()
        return bp

    def toggle(self, path: str, line: int) -> Breakpoint | None:
        """Remove the breakpoint at ``line`` or add a plain one. Returns the added one."""
        existing = self.at(path, line)
        if existing is not None:
            self.remove(existing.id)
            return None
        return self.add(path, line)

    def remove(self, bp_id: int) -> Breakpoint | None:
        bp = self._by_id.pop(bp_id, None)
        if bp is not None:
            self._changed()
        return bp

    def remove_path(self, path: str) -> list[Breakpoint]:
        gone = self.for_path(path)
        for b in gone:
            del self._by_id[b.id]
        if gone:
            self._changed()
        return gone

    def clear(self) -> None:
        if self._by_id:
            self._by_id.clear()
            self._changed()

    def update(self, bp_id: int, **changes: Any) -> Breakpoint:
        """Change ``condition`` / ``hit_condition`` / ``log_message`` / ``enabled`` / ``line``
        (a new line drops the session state). ``KeyError`` for an unknown id."""
        bp = self._by_id[bp_id]
        allowed = {"condition", "hit_condition", "log_message", "enabled", "line"}
        bad = set(changes) - allowed
        if bad:
            raise TypeError(f"cannot change {sorted(bad)}")
        if "line" in changes and changes["line"] != bp.line:
            bp = bp.unverified()
            changes["line"] = max(0, int(changes["line"]))
        new = dataclasses.replace(bp, **changes)
        if new != self._by_id[bp_id]:
            self._by_id[bp_id] = new
            self._changed()
        return new

    def set_enabled(self, bp_id: int, enabled: bool) -> Breakpoint:
        return self.update(bp_id, enabled=enabled)

    def set_all_enabled(self, enabled: bool) -> None:
        for bp_id in list(self._by_id):
            self.update(bp_id, enabled=enabled)

    def rename_under(self, old: str, new: str) -> list[tuple[str, str]]:
        """``old`` (a file or a folder) was renamed to ``new``: move the breakpoints of every
        file at or below it. Returns ``(old path, new path)`` per moved file."""
        old_key = path_key(old).rstrip("\\/")
        moved: list[tuple[str, str]] = []
        for path in self.paths():
            key = path_key(path)
            if key == old_key:
                target = new
            elif key.startswith(old_key + os.sep):
                target = os.path.join(new, os.path.relpath(path, old))
            else:
                continue
            if self.rename_path(path, target):
                moved.append((path, str(normalize_path(target))))
        return moved

    def remove_under(self, path: str) -> list[str]:
        """``path`` (a file or a folder) was deleted: drop the breakpoints of every file at or
        below it. Returns the files that had some."""
        key0 = path_key(path).rstrip("\\/")
        gone: list[str] = []
        for p in self.paths():
            key = path_key(p)
            if (key == key0 or key.startswith(key0 + os.sep)) and self.remove_path(p):
                gone.append(p)
        return gone

    def rename_path(self, old: str, new: str) -> int:
        """A file was renamed / saved under another name: move its breakpoints."""
        moved = self.for_path(old)
        if not moved:
            return 0
        spelling = str(normalize_path(new))
        for b in moved:
            self._by_id[b.id] = dataclasses.replace(b.unverified(), path=spelling)
        self._changed()
        return len(moved)

    def shift(self, path: str, line: int, lines_added: int, *, column: int = 1) -> bool:
        """Keep breakpoints on their text after an edit at 0-based ``(line, column)`` that
        changed the line count by ``lines_added`` (Scintilla's ``linesAdded``).

        * Insertion (``lines_added > 0``): breakpoints below ``line`` move down; one *on*
          ``line`` moves too when the insertion starts at column 0 (its text was pushed down).
        * Deletion (``lines_added < 0``): breakpoints on the joined lines
          ``line+1 … line-lines_added`` move up onto ``line``; if several end up there only
          one is kept — the topmost (column > 0: the text of ``line`` survives) or the
          bottommost (column 0: the text of the last joined line is what remains). Those
          below move up.

        Returns True if anything changed. Session state (``actual_line``) shifts alike.
        """
        if lines_added == 0:
            return False
        bps = self.for_path(path)
        if not bps:
            return False
        last = line - lines_added  # deletion: last joined line

        def moved(n: int) -> int:
            if lines_added > 0:
                return n + lines_added if n > line or (n == line and column == 0) else n
            if n > last:
                return n + lines_added
            return line if n > line else n

        changed = False
        if lines_added < 0:
            merged = [b for b in bps if line <= b.line <= last]  # sorted by line
            if len(merged) > 1:
                keep = merged[-1] if column == 0 else merged[0]
                for b in merged:
                    if b is not keep:
                        del self._by_id[b.id]
                bps = [b for b in bps if b.id in self._by_id]
                changed = True
        for b in bps:
            nl = moved(b.line)
            na = moved(b.actual_line) if b.actual_line is not None else None
            if nl != b.line or na != b.actual_line:
                self._by_id[b.id] = dataclasses.replace(b, line=nl, actual_line=na)
                changed = True
        if changed:
            self._changed()
        return changed

    # -- session state ---------------------------------------------------------------------
    def apply_status(self, statuses: Iterable[BreakpointStatus]) -> list[Breakpoint]:
        """Record what the adapter said; returns the breakpoints that changed."""
        out: list[Breakpoint] = []
        for st in statuses:
            bp = self._by_id.get(st.id)
            if bp is None:
                continue
            new = dataclasses.replace(
                bp,
                verified=st.verified,
                actual_line=st.line if st.line is not None else bp.actual_line,
                message=st.message,
                adapter_id=st.adapter_id if st.adapter_id is not None else bp.adapter_id,
            )
            if new != bp:
                self._by_id[bp.id] = new
                out.append(new)
        if out:
            self._changed()
        return out

    def clear_status(self) -> list[Breakpoint]:
        """The debug session ended: every breakpoint becomes unverified again."""
        out: list[Breakpoint] = []
        for bp_id, bp in list(self._by_id.items()):
            new = bp.unverified()
            if new != bp:
                self._by_id[bp_id] = new
                out.append(new)
        if out:
            self._changed()
        return out

    def by_adapter_id(self, adapter_id: int) -> Breakpoint | None:
        for b in self._by_id.values():
            if b.adapter_id == adapter_id:
                return b
        return None

    # -- persistence -----------------------------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"breakpoints": [b.to_json() for b in self.all()]}
        if self.function_breakpoints:
            out["function_breakpoints"] = [f.to_json() for f in self.function_breakpoints]
        if self.exception_filters:
            out["exception_filters"] = dict(self.exception_filters)
        if self.exception_conditions:
            out["exception_conditions"] = dict(self.exception_conditions)
        return out

    @classmethod
    def from_json(cls, data: Any) -> BreakpointStore:
        """Tolerant: malformed entries are skipped."""
        store = cls()
        if not isinstance(data, Mapping):
            return store
        for raw in _list(data.get("breakpoints")):
            path, line = raw.get("path"), raw.get("line")
            if not isinstance(path, str) or not path or not _is_int(line):
                continue
            store.add(
                path,
                line,
                condition=_str(raw.get("condition")),
                hit_condition=_str(raw.get("hit_condition")),
                log_message=_str(raw.get("log_message")),
                enabled=raw.get("enabled", True) is not False,
            )
        for raw in _list(data.get("function_breakpoints")):
            name = raw.get("name")
            if isinstance(name, str) and name:
                store.function_breakpoints.append(
                    FunctionBreakpoint(
                        name,
                        _str(raw.get("condition")),
                        _str(raw.get("hit_condition")),
                        raw.get("enabled", True) is not False,
                    )
                )
        filters = data.get("exception_filters")
        if isinstance(filters, Mapping):
            store.exception_filters = {str(k): v for k, v in filters.items() if isinstance(v, bool)}
        conds = data.get("exception_conditions")
        if isinstance(conds, Mapping):
            store.exception_conditions = {
                str(k): v for k, v in conds.items() if isinstance(v, str) and v
            }
        store.revision = 0
        return store

    # -- helpers ---------------------------------------------------------------------------
    def _spelling(self, path: str) -> str:
        key = path_key(path)
        for b in self._by_id.values():
            if path_key(b.path) == key:
                return b.path
        return str(normalize_path(path))

    def _changed(self) -> None:
        self.revision += 1


def _list(v: Any) -> list[Mapping[str, Any]]:
    return [x for x in v if isinstance(x, Mapping)] if isinstance(v, list) else []


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _is_int(v: Any) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)
