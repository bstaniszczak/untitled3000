"""``Window.groups`` / ``active_group`` / ``focus_group`` (Plugin API 1.2.0) without windows:
``WxWindow`` over a fake editor area. Picking by direction itself: ``core/group_nav.py``
(``tests/vectors/group_nav``); with real split groups: ``test_plugin_groups_ui.py`` (GUI)."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000.ui.plugins.wx_api import PluginRuntime, WxWindow


@dataclass(eq=False)
class FakeTabs:
    """Groups 7 | 3 over 5 (ids in display order: 7, 3, 5)."""

    rects: dict[int, tuple[int, int, int, int]] = field(
        default_factory=lambda: {
            7: (0, 0, 400, 600),
            3: (404, 0, 396, 298),
            5: (404, 302, 396, 298),
        }
    )
    shown: dict[int, Any] = field(default_factory=lambda: {7: "p7", 3: "p3", 5: None})
    active: int = 7
    mru: list[int] = field(default_factory=lambda: [5, 3, 7])
    selected: list[tuple[Any, bool]] = field(default_factory=list)

    def group_ids(self) -> list[int]:
        return [7, 3, 5]

    def groups(self) -> list[list[Any]]:
        return [["p7"], ["p3"], []]

    def group_selection(self, gid: int) -> Any:
        return self.shown[gid]

    def group_rect(self, gid: int) -> tuple[int, int, int, int]:
        return self.rects[gid]

    def active_group(self) -> int:
        return self.active

    def recent_groups(self) -> list[int]:
        return list(self.mru)

    def select_page(self, page: Any, *, focus: bool = False) -> None:
        self.selected.append((page, focus))
        self.active = next(g for g, p in self.shown.items() if p == page)


def window() -> tuple[WxWindow, FakeTabs]:
    nb = FakeTabs()
    area = SimpleNamespace(notebook=nb, window_id=0, floating=False)
    areas = SimpleNamespace(main=area, floating=lambda: [], active=area)
    frame = SimpleNamespace(
        notebook=nb, active_view=lambda: None, areas=areas, focus_area=lambda a: None
    )
    record = SimpleNamespace(name="vim", manifest=SimpleNamespace(version="1.0.0"))
    rt = PluginRuntime(SimpleNamespace(app=SimpleNamespace(windows=[])), record)  # type: ignore[arg-type]
    return WxWindow(frame, rt), nb  # type: ignore[arg-type]


def test_groups_and_active_group() -> None:
    w, nb = window()
    groups = w.groups()
    assert [g.index for g in groups] == [0, 1, 2]
    assert [g.rect for g in groups] == [nb.rects[7], nb.rects[3], nb.rects[5]]
    assert all(g.views == [] and g.active_view is None for g in groups)  # no editor pages
    assert w.active_group() == 0
    nb.active = 5
    assert w.active_group() == 2


def test_focus_group_by_index_and_direction() -> None:
    w, nb = window()
    assert w.focus_group(1)
    assert nb.selected[-1] == ("p3", True)
    assert w.active_group() == 1
    assert w.focus_group("left")
    assert w.active_group() == 0
    assert not w.focus_group("left")  # nothing there
    assert not w.focus_group(9)
    assert not w.focus_group(-1)
    nb.mru = [3, 7]
    assert w.focus_group("previous")
    assert w.active_group() == 1
    assert w.focus_group("next") is False  # group 5 shows nothing to focus
    assert w.focus_group(1)  # the active group itself


def test_focus_group_checks_its_argument() -> None:
    w, _nb = window()
    with pytest.raises(ValueError, match="unknown direction"):
        w.focus_group("back")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        w.focus_group(True)
    with pytest.raises(TypeError):
        w.focus_group(1.0)  # type: ignore[arg-type]
