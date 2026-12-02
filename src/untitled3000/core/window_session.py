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
