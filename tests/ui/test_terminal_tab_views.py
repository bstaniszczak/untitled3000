"""The views of a terminal's tab in the terminal manager, without a window (fake frame and
pane): which terminals get the bottom tabs, what the pane's body shows after selecting a
view / a terminal / closing one, the labels (a live title, the dot on *Console*) and who is
told that it is shown or left."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.core.claude_target import TargetRegistry
from untitled3000.core.terminal_profiles import Profile
from untitled3000.core.terminal_views import CONSOLE
from untitled3000.ui.terminal.manager import TabView, Terminal, TerminalManager

ROOT = Path("/proj")
LIST = "agent_changes"


class Settings:
    def get(self, _key: str, default: Any = None) -> Any:
        return default

    def subscribe(self, _fn: Any) -> Any:
        return type("S", (), {"dispose": lambda self: None})()


class Ext:
    def __init__(self) -> None:
        self.s: dict[str, Any] = {"claude_targets": TargetRegistry()}

    def has(self, name: str) -> bool:
        return name in self.s

    def get(self, name: str) -> Any:
        return self.s[name]


class App:
    def __init__(self) -> None:
        self.dispatcher = ManualDispatcher()
        self.settings = Settings()


class Panes:
    def __init__(self) -> None:
        self.shown = True

    def is_shown(self, _pane: str) -> bool:
        return self.shown


class Frame:
    def __init__(self) -> None:
        self.app, self.ext, self.panes = App(), Ext(), Panes()
        self.project_root: Path | None = ROOT


class Strip:
    def set_items(self, _items: Any, _current: Any) -> None:
        pass


class Pane:
    """What the manager asks of the Terminal pane."""

    def __init__(self) -> None:
        self.strip = Strip()
        self.extras: dict[str, Any] = {}
        self.labels: list[tuple[str, str]] = []
        self.shown = CONSOLE

    def add_extra(self, key: str, window: Any) -> None:
        self.extras[key] = window

    def remove_extra(self, key: str) -> None:
        self.extras.pop(key, None)

    def show_views(self, labels: Any, selected: str) -> None:
        self.labels, self.shown = list(labels), selected


class Calls:
    def __init__(self) -> None:
        self.shown = 0
        self.focused = 0
        self.left: list[str] = []
        self.files = 0
        self.marks: set[str] = set()

    def view(self) -> TabView:
        def shown() -> None:
            self.shown += 1

        def focus() -> None:
            self.focused += 1

        return TabView(
            LIST,
            lambda: f"Agent changes ({self.files})" if self.files else "Agent changes",
            object(),  # type: ignore[arg-type]
            lambda t: t.is_claude,
            shown=shown,
            focus=focus,
            console_mark=lambda tid: tid in self.marks,
            left=self.left.append,
        )


def _terminal(m: TerminalManager, tid: str, kind: str, root: Path = ROOT) -> Terminal:
    profile = Profile(id=kind, name=kind, kind=kind, command=(kind,))  # type: ignore[arg-type]
    t = Terminal(tid, root, root, profile=profile, state="running")
    m.terminals[tid] = t
    return t


def _manager() -> tuple[TerminalManager, Pane, Calls, Any]:
    frame: Any = Frame()
    pane = Pane()
    m = TerminalManager(frame, pane)  # type: ignore[arg-type]
    calls = Calls()
    m.add_tab_view(calls.view())
    return m, pane, calls, frame


def test_only_a_claude_terminal_has_the_bottom_tabs() -> None:
    m, pane, calls, _frame = _manager()
    assert pane.extras.keys() == {LIST} and pane.labels == []  # no terminal: no tabs
    _terminal(m, "sh", "shell")
    m.select("sh")
    assert pane.labels == [] and pane.shown == CONSOLE and calls.shown == 0
    _terminal(m, "c1", "claude")
    m.select("c1")
    assert pane.labels == [(CONSOLE, "Console"), (LIST, "Agent changes")]
    assert pane.shown == CONSOLE  # the console until the view is chosen
    # its label is on screen: the view is told (it keeps the label's number current)
    assert calls.shown == 1 and not m.tab_view_visible(LIST)
    m.select("sh")
    assert pane.labels == []


def test_a_bottom_tab_click_shows_the_view_and_tells_it() -> None:
    m, pane, calls, _frame = _manager()
    _terminal(m, "c1", "claude")
    m.select("c1")
    m.strip_action("view", LIST)
    assert pane.shown == LIST and m.tab_view_visible(LIST)
    assert calls.shown >= 1 and calls.focused == 1 and calls.left == []
    m.strip_action("view", CONSOLE)
    assert pane.shown == CONSOLE and not m.tab_view_visible(LIST)
    assert calls.left == ["c1"]  # back at the console of c1


def test_each_terminal_remembers_its_view() -> None:
    m, pane, _calls, _frame = _manager()
    _terminal(m, "c1", "claude")
    _terminal(m, "c2", "claude")
    _terminal(m, "sh", "shell")
    m.select("c1")
    m.show_tab_view("c1", LIST)
    m.select("c2")
    assert pane.shown == CONSOLE
    m.select("sh")
    assert pane.shown == CONSOLE and pane.labels == []
    m.select("c1")
    assert pane.shown == LIST
    # a view of a terminal that is not the current one: nothing on screen changes
    m.show_tab_view("c2", LIST)
    assert m.current() is m.terminals["c1"] and m.view_key(m.terminals["c2"]) == LIST


def test_a_shell_never_shows_the_view() -> None:
    m, pane, _calls, _frame = _manager()
    _terminal(m, "sh", "shell")
    m.select("sh")
    m.show_tab_view("sh", LIST)
    assert pane.shown == CONSOLE and not m.tab_view_visible(LIST)


def test_the_title_and_the_dot_follow_the_view() -> None:
    m, pane, calls, _frame = _manager()
    _terminal(m, "c1", "claude")
    m.select("c1")
    m.show_tab_view("c1", LIST)
    calls.files = 3
    calls.marks.add("c1")
    m.refresh_tab_views()
    assert pane.labels == [(CONSOLE, "Console ●"), (LIST, "Agent changes (3)")]
    m.show_tab_view("c1", CONSOLE)  # in view: no dot, even if the view still says so
    assert pane.labels == [(CONSOLE, "Console"), (LIST, "Agent changes (3)")]


def test_a_hidden_pane_shows_nothing_to_the_view() -> None:
    m, _pane, calls, frame = _manager()
    _terminal(m, "c1", "claude")
    m.select("c1")
    frame.panes.shown = False
    n = calls.shown
    m.show_tab_view("c1", LIST, focus=False)
    assert not m.tab_view_visible(LIST) and calls.shown == n and calls.focused == 0
    frame.panes.shown = True
    m.refresh()  # what the pane's on_shown does
    assert m.tab_view_visible(LIST) and calls.shown == n + 1


def test_another_project_has_its_own_terminal_and_view() -> None:
    m, pane, _calls, frame = _manager()
    _terminal(m, "c1", "claude")
    m.select("c1")
    m.show_tab_view("c1", LIST)
    frame.project_root = Path("/other")
    m.refresh()
    assert pane.labels == [] and pane.shown == CONSOLE and not m.tab_view_visible(LIST)
    frame.project_root = ROOT
    m.refresh()
    assert pane.shown == LIST


def test_closing_the_terminal_forgets_its_view() -> None:
    m, pane, _calls, _frame = _manager()
    t = _terminal(m, "c1", "claude")
    m.select("c1")
    m.show_tab_view("c1", LIST)
    t.state = "exited"
    m.close(t)
    assert "c1" not in m.tab_view_of and pane.shown == CONSOLE and pane.labels == []


def test_a_removed_view_leaves_the_console() -> None:
    frame: Any = Frame()
    pane = Pane()
    m = TerminalManager(frame, pane)  # type: ignore[arg-type]
    sub = m.add_tab_view(Calls().view())
    _terminal(m, "c1", "claude")
    m.select("c1")
    m.show_tab_view("c1", LIST)
    sub.dispose()
    assert pane.extras == {} and pane.shown == CONSOLE and pane.labels == []
