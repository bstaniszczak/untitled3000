"""Extension points of the main window: how a subsystem plugs into ``MainFrame`` without
editing ``main_frame.py`` (docs/dev/extensions.md).

A *subsystem* (MicroPython today; terminal, Claude Code bridge …) is a module listed in
:mod:`untitled3000.ui.subsystems` whose ``install(frame)`` registers what it contributes
through ``frame.ext`` (:class:`FrameExtensions`):

* **panes** — :meth:`~FrameExtensions.add_pane` (``ui/panes.py`` specs: default dock side,
  size, layer / row / position; the layout is saved per project with every other pane;
  ``on_shown`` builds the content lazily when the pane becomes visible);
* **status-bar fields** — :meth:`~FrameExtensions.add_status_field` (a :class:`StatusField`
  after the built-in fields, ordered by ``order``; text via :meth:`StatusFields.set`; a
  click runs ``on_click`` or pops up ``menu`` entries);
* **context keys** for ``when`` clauses — :meth:`~FrameExtensions.add_context_keys` (the
  subsystem module documents them in its ``CONTEXT_KEYS`` dict);
* **workspace hooks** — :meth:`~FrameExtensions.add_workspace_hook`: a project shown,
  parked, discarded; "keep this workspace alive" (pinning against ``projects.keep_warm``,
  ARCHITECTURE §7); warnings before the window closes;
* **menus** — :meth:`~FrameExtensions.add_menu` (the plugin manifests' ``menu`` entries,
  merged into the menu bar the same way);
* **editor context menu** — :meth:`~FrameExtensions.add_editor_menu`: a group of entries
  (commands with args, submenus) after the built-in groups of the right-click menu;
* **theme / layout / close** callbacks — :meth:`~FrameExtensions.on_theme`,
  :meth:`~FrameExtensions.on_layout_change`, :meth:`~FrameExtensions.on_close`;
* **named services** — :meth:`~FrameExtensions.provide` / :meth:`~FrameExtensions.get`
  (``frame.ext.get("micropython")``), so commands find a subsystem's per-window object.

Everything here runs on the GUI thread. Every ``add_*`` / ``on_*`` returns a
:class:`~untitled3000.core.disposable.Disposable` except :meth:`~FrameExtensions.add_pane`
(AUI panes live as long as the window).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.disposable import Disposable
from untitled3000.core.plugin_manifest import MenuContribution, merge_menu

if TYPE_CHECKING:
    from untitled3000.core.theme import Theme
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.editor_menu import Entry
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.panes import PaneSpec

type ContextProvider = Callable[[wx.Window | None], Mapping[str, Any]]
#: ``provider(view)`` → one group of the editor's right-click menu (``None`` = separator
#: inside the group), or ``None`` / empty when it has nothing for this view.
type EditorMenuProvider = Callable[[EditorView], Sequence[Entry | None] | None]
type MenuEntries = list[tuple[str, str]]  # (label, command id)


def _remove[T](items: list[T], item: T) -> Disposable:
    def remove() -> None:
        if item in items:
            items.remove(item)

    return Disposable(remove)


# == status bar ==============================================================================
@dataclass(frozen=True)
class StatusField:
    """A status-bar field contributed by a subsystem.

    ``width`` in pixels; ``collapse_when_empty`` = no room while its text is empty (the
    debug session field). A click on a non-empty field calls ``on_click(position)`` or, with
    ``menu``, pops up its ``(label, command id)`` entries. Fields follow the built-in ones,
    sorted by ``order`` (then registration).
    """

    name: str
    width: int
    order: int = 100
    collapse_when_empty: bool = False
    on_click: Callable[[wx.Point], None] | None = None
    menu: Callable[[], MenuEntries] | None = None


class StatusFields:
    """The contributed fields of one status bar (after ``fixed`` built-in fields).

    Fields and texts may be set before the status bar exists (subsystems are installed
    while the window is being built); :meth:`attach` applies them.
    """

    def __init__(self, fixed: int) -> None:
        self.fixed = fixed
        self.fields: list[StatusField] = []
        self._texts: dict[str, str] = {}
        self._tips: dict[str, str] = {}
        self.bar: wx.StatusBar | None = None
        self._relayout: Callable[[], None] = lambda: None
        self._run_command: Callable[[str], object] = lambda _cid: None

    def add(self, spec: StatusField) -> Disposable:
        if any(f.name == spec.name for f in self.fields):
            raise ValueError(f"status field {spec.name!r} exists already")
        at = next((i for i, f in enumerate(self.fields) if f.order > spec.order), len(self.fields))
        self.fields.insert(at, spec)
        self._texts.setdefault(spec.name, "")
        self._apply()

        def remove() -> None:
            if spec in self.fields:
                self.fields.remove(spec)
                self._texts.pop(spec.name, None)
                self._tips.pop(spec.name, None)
                self._apply()

        return Disposable(remove)

    def attach(
        self,
        bar: wx.StatusBar,
        *,
        relayout: Callable[[], None],
        run_command: Callable[[str], object],
    ) -> None:
        """Bind to the frame's status bar; ``relayout`` recomputes all field widths."""
        self.bar = bar
        self._relayout = relayout
        self._run_command = run_command
        self._apply()

    def count(self) -> int:
        return self.fixed + len(self.fields)

    def index(self, name: str) -> int:
        for i, f in enumerate(self.fields):
            if f.name == name:
                return self.fixed + i
        raise KeyError(name)

    def text(self, name: str) -> str:
        return self._texts.get(name, "")

    def set(self, name: str, text: str) -> None:
        if name not in self._texts:
            raise KeyError(name)
        old = self._texts[name]
        if old == text and (self.bar is None or self.bar.GetStatusText(self.index(name)) == text):
            return
        self._texts[name] = text
        if self.bar is None:
            return
        spec = self.fields[self.index(name) - self.fixed]
        self.bar.SetStatusText(text, self.index(name))
        if spec.collapse_when_empty and bool(old) != bool(text):
            self._relayout()

    def set_tip(self, name: str, tip: str) -> None:
        """The tooltip of a field (shown while the mouse rests on it; ``""`` = none)."""
        if name not in self._texts:
            raise KeyError(name)
        if tip:
            self._tips[name] = tip
        else:
            self._tips.pop(name, None)

    def tip_at(self, pos: wx.Point) -> str:
        """The tooltip of the contributed field under ``pos`` (``""``: none)."""
        bar = self.bar
        if bar is None:
            return ""
        for i, f in enumerate(self.fields):
            if self._texts.get(f.name) and bar.GetFieldRect(self.fixed + i).Contains(pos):
                return self._tips.get(f.name, "")
        return ""

    def widths(self) -> list[int]:
        return [
            0 if f.collapse_when_empty and not self._texts.get(f.name) else f.width
            for f in self.fields
        ]

    def click(self, pos: wx.Point) -> bool:
        """A click at ``pos`` on a contributed field: handled (True) or not ours."""
        bar = self.bar
        if bar is None:
            return False
        for i, f in enumerate(self.fields):
            if not self._texts.get(f.name) or not bar.GetFieldRect(self.fixed + i).Contains(pos):
                continue
            if f.on_click is not None:
                f.on_click(pos)
            elif f.menu is not None:
                self._popup(f.menu(), pos)
            return True
        return False

    def _popup(self, entries: MenuEntries, pos: wx.Point) -> None:
        bar = self.bar
        if bar is None or not entries:
            return
        menu = wx.Menu()
        for label, cmd in entries:
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda e, c=cmd: self._run_command(c), item)
        bar.PopupMenu(menu, pos)
        menu.Destroy()

    def _apply(self) -> None:
        bar = self.bar
        if bar is None:
            return
        if bar.GetFieldsCount() != self.count():
            bar.SetFieldsCount(self.count())
        self._relayout()
        for i, f in enumerate(self.fields):
            text = self._texts.get(f.name, "")
            if bar.GetStatusText(self.fixed + i) != text:
                bar.SetStatusText(text, self.fixed + i)


# == workspaces ==============================================================================
@dataclass(frozen=True)
class WorkspaceHook:
    """Callbacks around a window's workspaces (one per project, ``root=None`` = the
    no-project window); every one is optional.

    * ``shown(root, warm)`` — the workspace is now the visible one (``warm``: resumed from
      the parked set; else restored from its session on disk);
    * ``parked(root)`` — it was hidden by a project switch (kept alive, still receiving file
      events);
    * ``discarded(root)`` — a parked workspace was freed (fell out of ``projects.keep_warm``);
    * ``keep_alive(root)`` — True pins the workspace: it is parked even with
      ``keep_warm = 0`` and never discarded (a live terminal process, ARCHITECTURE §7);
    * ``close_warnings()`` — reasons to confirm before the window closes ("Claude Code is
      running in pauzora"); the user can still cancel the close.
    """

    shown: Callable[[Path | None, bool], None] | None = None
    parked: Callable[[Path | None], None] | None = None
    discarded: Callable[[Path | None], None] | None = None
    keep_alive: Callable[[Path | None], bool] | None = None
    close_warnings: Callable[[], list[str]] | None = None


# == the registry ============================================================================
class FrameExtensions:
    """The extension points of one ``MainFrame`` (``frame.ext``)."""

    def __init__(self, frame: MainFrame, *, fixed_status_fields: int) -> None:
        self.frame = frame
        self.status = StatusFields(fixed_status_fields)
        self._services: dict[str, Any] = {}
        self._pane_shown: dict[str, Callable[[], None]] = {}
        self._context: list[ContextProvider] = []
        self._hooks: list[WorkspaceHook] = []
        self._menus: list[MenuContribution] = []
        self._menu_hidden: list[tuple[str, Callable[[], bool]]] = []
        self._editor_menu: list[EditorMenuProvider] = []
        self._theme: list[Callable[[Theme], None]] = []
        self._layout: list[Callable[[], None]] = []
        self._close: list[Callable[[], None]] = []

    # -- named services --------------------------------------------------------------------
    def provide(self, name: str, service: Any) -> Disposable:
        if name in self._services:
            raise ValueError(f"service {name!r} exists already")
        self._services[name] = service
        return Disposable(lambda: self._services.pop(name, None))

    def get(self, name: str) -> Any:
        """A subsystem's per-window object (``KeyError`` when not installed)."""
        return self._services[name]

    def has(self, name: str) -> bool:
        return name in self._services

    # -- panes -----------------------------------------------------------------------------
    def add_pane(
        self,
        spec: PaneSpec,
        window: wx.Window,
        *,
        on_shown: Callable[[], None] | None = None,
        update: bool = True,
    ) -> None:
        """Register a dockable pane (``ui/panes.py``): its spec is the default placement,
        the per-project layout (AUI perspective) keeps the user's. ``on_shown`` runs after
        every layout change while the pane is visible (build the content lazily there).
        Toggle it with a ``<area>.toggle_<pane>`` command calling ``frame.panes.toggle``
        then ``frame.after_layout_change()``."""
        self.frame.panes.add(spec, window, update=update)
        if on_shown is not None:
            self._pane_shown[spec.name] = on_shown

    def remove_pane(self, name: str) -> None:
        """Take a pane added with :meth:`add_pane` out again (a plugin stopped) and destroy
        its window; the layout keeps its place for when it comes back."""
        self._pane_shown.pop(name, None)
        window = self.frame.panes.remove(name)
        if window is not None:
            window.Destroy()

    # -- status bar ------------------------------------------------------------------------
    def add_status_field(self, spec: StatusField) -> Disposable:
        return self.status.add(spec)

    # -- context keys ----------------------------------------------------------------------
    def add_context_keys(self, provider: ContextProvider) -> Disposable:
        """``provider(focus)`` → keys for ``when`` clauses (``focus`` = the window with the
        keyboard focus). Called for every key press and menu opening: keep it cheap."""
        self._context.append(provider)
        return _remove(self._context, provider)

    def context_keys(self, focus: wx.Window | None) -> dict[str, Any]:
        keys: dict[str, Any] = {}
        for provider in self._context:
            keys.update(provider(focus))
        return keys

    # -- workspaces ------------------------------------------------------------------------
    def add_workspace_hook(self, hook: WorkspaceHook) -> Disposable:
        self._hooks.append(hook)
        return _remove(self._hooks, hook)

    def workspace_shown(self, root: Path | None, *, warm: bool) -> None:
        for h in list(self._hooks):
            if h.shown is not None:
                h.shown(root, warm)

    def workspace_parked(self, root: Path | None) -> None:
        for h in list(self._hooks):
            if h.parked is not None:
                h.parked(root)

    def workspace_discarded(self, root: Path | None) -> None:
        for h in list(self._hooks):
            if h.discarded is not None:
                h.discarded(root)

    def keeps_alive(self, root: Path | None) -> bool:
        """Whether some subsystem pins the workspace of ``root``."""
        return any(h.keep_alive is not None and h.keep_alive(root) for h in self._hooks)

    def close_warnings(self) -> list[str]:
        out: list[str] = []
        for h in self._hooks:
            if h.close_warnings is not None:
                out.extend(h.close_warnings())
        return out

    # -- menus -----------------------------------------------------------------------------
    def add_menu(self, items: Iterable[MenuContribution]) -> Disposable:
        """Menu bar entries (appended after a separator to the top-level menu with that
        caption, or a new menu before Help) — like a plugin manifest's ``menu``."""
        added = list(items)
        self._menus.extend(added)
        self._rebuild_menus()

        def remove() -> None:
            for item in added:
                if item in self._menus:
                    self._menus.remove(item)
            self._rebuild_menus()

        return Disposable(remove)

    def extend_menu(self, spec: list[Any]) -> list[Any]:
        return merge_menu(spec, self._menus) if self._menus else spec

    def hide_menu_when(self, caption: str, hidden: Callable[[], bool]) -> Disposable:
        """Leave the top-level menu ``caption`` out of the menu bar while ``hidden()`` is
        true (e.g. *Claude* without Claude Code). Call :meth:`refresh_menus` when the answer
        changes."""
        self._menu_hidden.append((caption, hidden))
        self._rebuild_menus()

        def remove() -> None:
            if (caption, hidden) in self._menu_hidden:
                self._menu_hidden.remove((caption, hidden))
            self._rebuild_menus()

        return Disposable(remove)

    def menu_hidden(self, caption: str) -> bool:
        return any(c == caption and hidden() for c, hidden in self._menu_hidden)

    def refresh_menus(self) -> None:
        """Rebuild the menu bar (a menu's visibility changed)."""
        self._rebuild_menus()

    def add_editor_menu(self, provider: EditorMenuProvider) -> Disposable:
        """A group of the editor's right-click menu (``ui/editor_menu.py``), after the
        built-in groups, in registration order. ``provider(view)`` runs every time the menu
        opens (the caret is already on the clicked spot): return ``Entry`` items — commands
        with ``args`` / ``label``, ``Entry.submenu(label, children)`` — or ``None`` to add
        nothing. Keep it cheap: no I/O, no waiting for a language server."""
        self._editor_menu.append(provider)
        return _remove(self._editor_menu, provider)

    def editor_menu_groups(self, view: EditorView) -> list[list[Entry | None]]:
        groups: list[list[Entry | None]] = []
        for provider in list(self._editor_menu):
            items = list(provider(view) or ())
            if any(e is not None for e in items):
                groups.append(items)
        return groups

    def _rebuild_menus(self) -> None:
        if self.frame.GetMenuBar() is not None:  # not yet built while the window is created
            self.frame.rebuild_menus()

    # -- theme / layout / close ------------------------------------------------------------
    def on_theme(self, fn: Callable[[Theme], None]) -> Disposable:
        self._theme.append(fn)
        return _remove(self._theme, fn)

    def on_layout_change(self, fn: Callable[[], None]) -> Disposable:
        self._layout.append(fn)
        return _remove(self._layout, fn)

    def on_close(self, fn: Callable[[], None]) -> Disposable:
        """Runs once while the window is destroyed (after the session was saved): stop
        processes, close connections."""
        self._close.append(fn)
        return _remove(self._close, fn)

    def apply_theme(self, theme: Theme) -> None:
        for fn in list(self._theme):
            fn(theme)

    def after_layout_change(self) -> None:
        panes = self.frame.panes
        for name, fn in list(self._pane_shown.items()):
            if panes.is_shown(name):
                fn()
        for fn in list(self._layout):
            fn()

    def close(self) -> None:
        fns, self._close = self._close, []
        for fn in fns:
            fn()
