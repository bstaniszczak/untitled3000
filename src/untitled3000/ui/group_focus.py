"""Focusing a tab group by index or direction: shared by the plugin API's
``Window.focus_group`` (``ui/plugins/wx_api.py``) and the ``view.focus_group`` command, so
both pick the same group (``core/group_nav.pick_group``) with the same direction names."""

from __future__ import annotations

from typing import Any

from untitled3000.core.group_nav import Direction, pick_group


def focus_group(frame: Any, target: int | Direction) -> bool:
    """Activate the group ``target`` names in ``frame``'s editor area and put the keyboard
    focus into its tab: an index in display order, or a direction of
    :data:`~untitled3000.core.group_nav.DIRECTIONS` (validated by the caller). False when
    there is no such group or it shows no tab."""
    nb = frame.notebook
    gids = nb.group_ids()
    if isinstance(target, int):
        index: int | None = target if 0 <= target < len(gids) else None
    else:
        active = nb.active_group()
        index = pick_group(
            [nb.group_rect(g) for g in gids],
            gids.index(active) if active in gids else 0,
            target,
            ref=caret_point(frame),
            recent=[gids.index(g) for g in nb.recent_groups() if g in gids],
        )
    page = nb.group_selection(gids[index]) if index is not None else None
    if page is None:
        return False
    nb.select_page(page, focus=True)
    return True


def caret_point(frame: Any) -> tuple[int, int] | None:
    """The active editor's caret in the editor area's client coordinates."""
    ed = frame.active_view()
    if ed is None:
        return None
    pt = frame.notebook.ScreenToClient(ed.ClientToScreen(ed.PointFromPosition(ed.GetCurrentPos())))
    return (pt.x, pt.y)
