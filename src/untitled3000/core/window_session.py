"""Floating editor windows in the session: ``misc["windows"]`` (see docs/dev/floating-windows.md).

The session's ``groups`` / ``layout`` / ``active_group`` stay the *main* window's, exactly as
before; floating windows are an extra list in the free-form ``misc`` object, so ``SCHEMA_VERSION``
stays 1 and an older build simply ignores them (their hot-exit buffers come back there as
recovered tabs, ``SessionStore._recover_orphans``).

Parsing is strict and never raises: a window that is not an object, has no usable geometry or
no tabs is dropped with a log line; a broken layout tree falls back to one row of groups; bad
group entries are skipped. :func:`fit_geometry` puts a restored window on the monitors that
are connected now (``core/screen``).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from untitled3000.core import tab_layout
from untitled3000.core.screen import Rect, fit_on_screen
from untitled3000.core.session import (
    GroupState,
    Session,
    ViewState,
    WindowGeometry,
)
from untitled3000.core.windows import MAX_GROUPS, MAX_WINDOWS  # caps: saved and restored

log = logging.getLogger(__name__)

MISC_KEY = "windows"
ACTIVE_KEY = "active_window"


@dataclass(slots=True)
class FloatingWindowState:
    """One floating window: where it is, and its groups of tabs."""

    geometry: WindowGeometry
    groups: list[GroupState] = field(default_factory=lambda: [GroupState()])
    layout: tab_layout.Node = 0  # over group indices 0..len(groups)-1, each exactly once
    active_group: int = 0

    def views(self) -> list[ViewState]:
        return [v for g in self.groups for v in g.tabs]

    def to_json(self) -> dict[str, Any]:
        """At most :data:`MAX_GROUPS` groups are written (the rest could not be restored)."""
        groups, layout, active = self.groups, self.layout, self.active_group
        if len(groups) > MAX_GROUPS:
            log.warning(
                "floating window has %d groups, saving the first %d", len(groups), MAX_GROUPS
            )
            keep = list(range(MAX_GROUPS))
            groups = groups[:MAX_GROUPS]
            layout = tab_layout.restrict(layout, keep) or 0
            active = min(active, MAX_GROUPS - 1)
        index = {i: i for i in range(len(groups))}
        return {
            **self.geometry.to_json(),
            "groups": [g.to_json() for g in groups],
            "layout": tab_layout.to_json(layout, index),
            "active_group": active,
        }

    @classmethod
    def from_json(cls, d: Any) -> FloatingWindowState | None:
        """None (with a log line) when ``d`` is not a usable window."""
        if not isinstance(d, dict):
            log.warning("floating window dropped: not an object")
            return None
        geometry = WindowGeometry.from_json(d)
        if geometry is None:
            log.warning("floating window dropped: bad geometry")
            return None
        raw = d.get("groups")
        groups: list[GroupState] = []
        if isinstance(raw, list):
            groups = [GroupState.from_json(g) for g in raw if isinstance(g, dict)][:MAX_GROUPS]
        if not any(g.tabs for g in groups):
            log.warning("floating window dropped: no tabs")
            return None
        count = len(groups)
        layout = tab_layout.from_json(d.get("layout"), count)
        if layout is None:
            log.warning("floating window layout invalid; groups laid out in a row")
            layout = tab_layout.flat("horizontal", [], count)
        active = d.get("active_group")
        if not isinstance(active, int) or isinstance(active, bool):
            active = 0
        return cls(geometry, groups, layout, min(max(active, 0), count - 1))


def windows_to_json(windows: Sequence[FloatingWindowState]) -> list[dict[str, Any]]:
    """The value of ``misc["windows"]``; windows without tabs are left out, and at most
    :data:`MAX_WINDOWS` are written (what a load would keep)."""
    return [w.to_json() for w in windows if w.views()][:MAX_WINDOWS]


def _parse_indexed(misc: Any) -> list[tuple[int, FloatingWindowState]]:
    """``(position in the saved list, window)`` of every usable window."""
    if not isinstance(misc, dict) or MISC_KEY not in misc:
        return []
    raw = misc[MISC_KEY]
    if not isinstance(raw, list):
        log.warning("misc.windows ignored: not a list")
        return []
    out: list[tuple[int, FloatingWindowState]] = []
    for pos, item in enumerate(raw):
        if len(out) >= MAX_WINDOWS:
            log.warning("misc.windows: more than %d windows, the rest dropped", MAX_WINDOWS)
            break
        try:
            w = FloatingWindowState.from_json(item)
        except Exception:  # defensive: a bug here must not block opening the project
            log.exception("floating window dropped: unreadable")
            continue
        if w is not None:
            out.append((pos, w))
    return out


def parse_windows(misc: Any) -> list[FloatingWindowState]:
    """The floating windows saved in a session's ``misc`` (never raises)."""
    return [w for _, w in _parse_indexed(misc)]


def parse_active_window(misc: Any) -> int | None:
    """The window that was active: an index into :func:`parse_windows`'s result, or None
    for the main window. ``misc["active_window"]`` is 0 = main, ``n`` = the n-th saved
    floating window (1-based); absent, -1, not an integer, out of range or pointing at a
    dropped window all mean the main window. Never raises."""
    if not isinstance(misc, dict):
        return None
    saved = misc.get(ACTIVE_KEY)
    if not isinstance(saved, int) or isinstance(saved, bool) or saved < 1:
        return None
    for i, (pos, _) in enumerate(_parse_indexed(misc)):
        if pos == saved - 1:
            return i
    return None


def set_windows(
    session: Session, windows: Sequence[FloatingWindowState], active: int | None = None
) -> None:
    """Store ``windows`` in ``session.misc`` (the keys are removed when there are none, so
    sessions without floating windows stay byte-identical to older files). ``active`` is
    the index into ``windows`` of the active window, None for the main window."""
    data = windows_to_json(windows)
    session.misc.pop(ACTIVE_KEY, None)
    if not data:
        session.misc.pop(MISC_KEY, None)
        return
    session.misc[MISC_KEY] = data
    if active is not None and 0 <= active < len(windows) and windows[active].views():
        pos = sum(1 for w in windows[:active] if w.views())
        if pos < len(data):  # not beyond the cap
            session.misc[ACTIVE_KEY] = pos + 1


def floating_windows(session: Session) -> list[FloatingWindowState]:
    return parse_windows(session.misc)


def store_windows(session: Session, windows: Sequence[FloatingWindowState]) -> None:
    """Write ``windows`` (as parsed from ``session.misc``, maybe changed since) back, keeping
    which one was active. Nothing changes when the session has no ``misc["windows"]``."""
    if MISC_KEY not in session.misc:
        return
    set_windows(session, windows, parse_active_window(session.misc))


def _as_recovered(v: ViewState) -> None:
    """``v`` becomes an untitled ``recovered-<id>`` tab holding its unsaved text, like
    ``SessionStore._recover_orphans`` makes them: nothing of the file stays (its syntax,
    disk state, preview), so it is neither checked against the file nor previewed."""
    assert v.buffer_id is not None
    v.path, v.untitled_id = None, v.buffer_id
    v.display_name = f"recovered-{v.buffer_id}"
    v.syntax = "plain"
    v.disk_mtime_ns = v.disk_size = None
    v.preview = v.preview_only = None


def dedupe(session: Session, windows: Sequence[FloatingWindowState]) -> int:
    """Each hot-exit buffer and each file once across the main window's groups and the
    floating ``windows`` (in place); returns the number of tabs dropped.

    After a downgrade and an upgrade the same ``buffer_id`` can be both a recovered main tab
    (``recovered-<id>``, ``SessionStore._recover_orphans`` of the older build) and a tab of a
    floating window: the floating window's entry is kept. A file open twice keeps the entry
    with unsaved text, else the floating window's (a second, different unsaved text of the
    same file stays as a ``recovered-<id>`` untitled tab). Empty groups stay (the UI prunes them);
    a window left without tabs is not restored."""
    from untitled3000.core.paths import path_key

    if not windows:
        return 0
    groups = [g for w in windows for g in w.groups] + list(session.groups)
    entries = [v for g in groups for v in g.tabs]
    keep: set[int] = set()  # id() of the winning ViewStates
    buffers: set[str] = set()
    by_path: dict[str, ViewState] = {}
    for v in entries:  # floating windows first: they win ties
        if v.buffer_id is not None:
            if v.buffer_id in buffers:
                continue
            buffers.add(v.buffer_id)
        if v.path is None:
            keep.add(id(v))
            continue
        key = path_key(v.path)
        first = by_path.get(key)
        if first is None:
            by_path[key] = v
            keep.add(id(v))
        elif first.buffer_id is None and v.buffer_id is not None:
            keep.discard(id(first))  # the copy with unsaved text wins
            by_path[key] = v
            keep.add(id(v))
        elif v.buffer_id is not None:  # two different unsaved texts: never lose one
            _as_recovered(v)
            keep.add(id(v))
    dropped = 0
    for g in groups:
        kept = [v for v in g.tabs if id(v) in keep]
        if len(kept) != len(g.tabs):
            dropped += len(g.tabs) - len(kept)
            g.active = min(g.active, max(len(kept) - 1, 0))
            g.tabs = kept
    if dropped:
        log.warning("session: %d duplicate tab(s) dropped across windows", dropped)
    return dropped


def fit_geometry(
    geometry: WindowGeometry, areas: Sequence[Rect], primary: int = 0
) -> WindowGeometry:
    """``geometry`` on the monitors connected now: unchanged when its title bar is reachable
    on one of ``areas`` (client rectangles of the displays), else moved (and shrunk) onto
    ``areas[primary]``. A maximized window keeps its flag; its rectangle is the restore size."""
    x, y, w, h = fit_on_screen(
        (geometry.x, geometry.y, geometry.width, geometry.height), areas, primary
    )
    return WindowGeometry(x, y, w, h, geometry.maximized)
