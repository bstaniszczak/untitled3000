"""Editor windows without wx: the main window and floating windows above the tab groups.

Each window owns one *editor area* (:class:`Area`): its tab groups, the split layout tree
over them (``core/tab_layout``) and the active group. Group ids are unique across all
windows; the main window has the id :data:`MAIN` (0) and always exists. Tabs are opaque
integer keys chosen by the caller (the UI uses its page ids); the model only knows which
group holds which tabs, in which order.

Everything is data: closing a floating window does not touch any widget, it returns the list
of :class:`Move` records (tab, source group, target group, index) that the UI then applies.
The tabs go to the main window's active group, in display order (groups left to right, top
to bottom, tabs in strip order), without any save prompt (the buffers are untouched).

The *area MRU* is the order in which areas were focused, most recent first; the active area
is its head. Closing a window drops it from the MRU.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from untitled3000.core import tab_layout

log = logging.getLogger(__name__)

MAIN = 0  # id of the main window
MAX_WINDOWS = 16  # floating windows (what a session saves and restores)
MAX_GROUPS = 16  # groups per window


@dataclass(eq=False)
class Area:
    """The editor area of one window."""

    window: int
    tabs: dict[int, list[int]] = field(default_factory=dict)  # group id -> tab keys
    layout: tab_layout.Node = 0
    active_group: int = 0

    def group_ids(self) -> list[int]:
        """Group ids in display order (the layout's leaves)."""
        return tab_layout.leaves(self.layout)


@dataclass(frozen=True, slots=True)
class Move:
    """One tab moved between groups: ``index`` is its position in ``to_group`` once all
    moves before it (and it) are applied in order."""

    tab: int
    from_group: int
    to_group: int
    index: int


class Windows:
    """The main window + floating windows, their areas and the area MRU."""

    def __init__(self, main_group: int = 0) -> None:
        self.areas: dict[int, Area] = {MAIN: Area(MAIN, {main_group: []}, main_group, main_group)}
        self._mru: list[int] = [MAIN]
        self._next_window = 1
        self._next_group = main_group + 1  # group ids are never reused

    # -- queries ------------------------------------------------------------------------------
    @property
    def main(self) -> Area:
        return self.areas[MAIN]

    def floating(self) -> list[int]:
        """Ids of the floating windows, oldest first."""
        return [w for w in self.areas if w != MAIN]

    def window_of_group(self, gid: int) -> int | None:
        for w, area in self.areas.items():
            if gid in area.tabs:
                return w
        return None

    def window_of_tab(self, tab: int) -> int | None:
        for w, area in self.areas.items():
            if any(tab in tabs for tabs in area.tabs.values()):
                return w
        return None

    def group_of_tab(self, tab: int) -> int | None:
        for area in self.areas.values():
            for gid, tabs in area.tabs.items():
                if tab in tabs:
                    return gid
        return None

    def mru(self) -> list[int]:
        """Window ids, most recently focused first (every window appears once)."""
        return list(self._mru)

    @property
    def active_window(self) -> int:
        """The window focused last (the main window until another is focused)."""
        return self._mru[0]

    @property
    def active_area(self) -> Area:
        return self.areas[self._mru[0]]

    # -- changes ------------------------------------------------------------------------------
    def _new_group_id(self) -> int:
        gid = self._next_group
        self._next_group += 1
        return gid

    def can_open_window(self) -> bool:
        """False at :data:`MAX_WINDOWS` floating windows (more could not be restored)."""
        return len(self.areas) - 1 < MAX_WINDOWS

    def can_split(self, gid: int) -> bool:
        """False for an unknown group or one whose window has :data:`MAX_GROUPS` groups."""
        w = self.window_of_group(gid)
        return w is not None and len(self.areas[w].tabs) < MAX_GROUPS

    def open_window(self, tabs: list[int] | None = None) -> int | None:
        """A new floating window with one group holding ``tabs`` (moved from wherever they
        are). Returns the window id (it becomes the active area), or None at the window cap.
        Window and group ids are never reused within a run."""
        if not self.can_open_window():
            return None
        wid = self._next_window
        self._next_window += 1
        gid = self._new_group_id()
        self.areas[wid] = Area(wid, {gid: []}, gid, gid)
        for tab in tabs or []:
            self.move_tab(tab, gid)
        self.focus(wid)
        return wid

    def focus(self, window: int) -> None:
        """``window`` was focused: it heads the area MRU. Unknown ids are ignored."""
        if window not in self.areas:
            return
        self._mru = [window, *(w for w in self._mru if w != window)]

    def focus_group(self, gid: int) -> None:
        """Group ``gid`` was focused: it becomes its window's active group and the window
        the active area."""
        w = self.window_of_group(gid)
        if w is None:
            return
        self.areas[w].active_group = gid
        self.focus(w)

    def add_tab(self, tab: int, gid: int, index: int | None = None) -> None:
        """Put a new ``tab`` into group ``gid`` (``index`` None = at the end). Raises
        ``KeyError`` for an unknown group and ``ValueError`` when the tab is already in a
        group (use :meth:`move_tab`)."""
        w = self.window_of_group(gid)
        if w is None:
            raise KeyError(gid)
        if self.group_of_tab(tab) is not None:
            raise ValueError(f"tab {tab} is already in a group")
        tabs = self.areas[w].tabs[gid]
        tabs.insert(len(tabs) if index is None else max(0, min(index, len(tabs))), tab)

    def remove_tab(self, tab: int) -> None:
        """A tab was closed. Floating windows are not closed here (the UI decides)."""
        for area in self.areas.values():
            for tabs in area.tabs.values():
                if tab in tabs:
                    tabs.remove(tab)
                    return

    def move_tab(self, tab: int, to_group: int, index: int | None = None) -> Move | None:
        """Move ``tab`` into ``to_group`` (``index`` None = at the end). None when the tab
        or group is unknown. The source window is left as is, even when empty."""
        src = self.group_of_tab(tab)
        if src is None or self.window_of_group(to_group) is None:
            return None
        src_tabs = self.areas[self.window_of_group(src) or MAIN].tabs[src]
        src_tabs.remove(tab)
        dst = self.areas[self.window_of_group(to_group) or MAIN].tabs[to_group]
        at = len(dst) if index is None else max(0, min(index, len(dst)))
        dst.insert(at, tab)
        return Move(tab, src, to_group, at)

    def close_window(self, window: int) -> list[Move]:
        """Close a floating window: its tabs move to the main window's active group, in
        display order. Returns the moves (empty for the main window, an unknown id or an
        empty window — the main window cannot be closed). The window leaves the MRU; the
        next most recent area becomes active."""
        if window == MAIN or window not in self.areas:
            return []
        area = self.areas[window]
        target = self.main.active_group
        order = [t for gid in area.group_ids() for t in area.tabs.get(gid, [])]
        # groups missing from the layout (a bug elsewhere) must not lose their tabs
        order += [t for gid, tabs in area.tabs.items() if gid not in area.group_ids() for t in tabs]
        moves: list[Move] = []
        for tab in order:
            move = self.move_tab(tab, target)
            if move is not None:
                moves.append(move)
        del self.areas[window]
        self._mru = [w for w in self._mru if w != window] or [MAIN]
        return moves

    # -- groups -------------------------------------------------------------------------------
    def split_group(self, gid: int, side: tab_layout.Side) -> int | None:
        """A new empty group beside ``gid`` in its window; returns its id (None for an
        unknown group or at :data:`MAX_GROUPS` groups in that window)."""
        w = self.window_of_group(gid)
        if w is None or not self.can_split(gid):
            return None
        area = self.areas[w]
        new = self._new_group_id()
        area.tabs[new] = []
        area.layout = tab_layout.insert_beside(area.layout, gid, new, side)
        return new

    def remove_group(self, gid: int, *, into: int | None = None) -> list[Move]:
        """Remove group ``gid`` from its window's layout; its tabs go to ``into`` (default:
        the group next to it in display order). Refuses (returns []) to remove a window's
        last group."""
        w = self.window_of_group(gid)
        if w is None:
            return []
        area = self.areas[w]
        ids = area.group_ids()
        if len(ids) <= 1:
            return []
        if into is None or into == gid or into not in area.tabs:
            i = ids.index(gid)
            into = ids[i + 1] if i + 1 < len(ids) else ids[i - 1]
        moves = [m for t in list(area.tabs[gid]) if (m := self.move_tab(t, into)) is not None]
        rest = tab_layout.remove(area.layout, gid)
        area.layout = rest if rest is not None else into
        del area.tabs[gid]
        if area.active_group == gid:
            area.active_group = into
        return moves
