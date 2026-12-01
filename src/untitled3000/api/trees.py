"""Tree views of a plugin (Plugin API 1.3.0): a native tree in a dockable pane — a database
browser, a list of signals, issues — that the editor draws, scrolls, filters and themes;
the plugin only says what the items are. Re-exported by :mod:`untitled3000.api`; author
guide: ``docs/dev/plugins.md``, "Tree views (API 1.3.0)".

::

    class Databases(api.TreeDataProvider):
        def children(self, parent):
            if parent is None:
                return [api.TreeItem("db1", "db1", icon="database", collapsible=True)]
            return load_tables(parent.id)          # or a coroutine: awaited by the editor

    tree = ctx.tree_view("databases", title="Databases", provider=Databases())
"""

from __future__ import annotations

import abc
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from untitled3000.core.disposable import Disposable

from .host import Pending

__all__ = ["TREE_ICONS", "TreeDataProvider", "TreeIcon", "TreeItem", "TreeView"]

type TreeIcon = Literal[
    "folder",
    "file",
    "database",
    "schema",
    "server",
    "table",
    "view",
    "column",
    "key",
    "index",
    "sequence",
    "function",
    "trigger",
    "user",
    "lock",
    "signal",
    "bus",
    "issue",
    "bug",
    "task",
    "warning",
    "error",
    "info",
    "check",
    "circle",
    "dot",
    "star",
    "play",
]

TREE_ICONS: tuple[str, ...] = (
    "folder",
    "file",
    "database",
    "schema",
    "server",
    "table",
    "view",
    "column",
    "key",
    "index",
    "sequence",
    "function",
    "trigger",
    "user",
    "lock",
    "signal",
    "bus",
    "issue",
    "bug",
    "task",
    "warning",
    "error",
    "info",
    "check",
    "circle",
    "dot",
    "star",
    "play",
)
"""The icons a :class:`TreeItem` can show — drawn by the editor in the theme's colours, sharp
at every display scale."""


@dataclass(frozen=True, slots=True)
class TreeItem:
    """One row of a :class:`TreeView`. Added in API 1.3.0.

    * ``id``: unique in the whole view (not only among its siblings) and stable across
      refreshes — the expanded / selected state, :meth:`TreeView.reveal` and the session
      go by it (e.g. ``"db1/public/users"``).
    * ``label``: the text; ``description``: shown after it (``users — 1,204 rows``).
    * ``icon``: a name of :data:`TREE_ICONS` (None: no icon); ``tooltip``: shown while the
      mouse rests on the row.
    * ``collapsible``: it has (or may have) children — asked from
      :meth:`TreeDataProvider.children` the first time it is expanded.
      ``expanded``: expanded the first time it is shown (afterwards the user's choice
      wins, also across restarts).
    * ``context``: a string for the ``when`` clauses of your context menu entries
      (``tree_item_context == 'table'``).
    * ``data``: any JSON value of yours, handed back with the item (commands of the context
      menu get it in ``item["data"]``).

    Checked when the editor gets it (a bad one shows an error row and is logged)."""

    id: str
    label: str
    description: str | None = None
    icon: TreeIcon | None = None
    tooltip: str | None = None
    collapsible: bool = False
    expanded: bool = False
    context: str | None = None
    data: Any = None


class TreeDataProvider:
    """What a :class:`TreeView` shows: subclass it and implement :meth:`children`; the
    other methods are optional hooks (they do nothing here). Everything is called on the
    GUI thread; an exception is written to the Plugins log. Added in API 1.3.0."""

    def children(
        self, parent: TreeItem | None
    ) -> Sequence[TreeItem] | Awaitable[Sequence[TreeItem]]:
        """The children of ``parent`` (None: the top-level items), in display order —
        asked only when they are about to be shown (lazily), again after
        :meth:`TreeView.refresh`. Return them, or an awaitable (a coroutine) that the editor
        runs on its asyncio loop — the row shows *Loading…* meanwhile. An exception (or a
        bad item) shows an error row under ``parent`` and goes to the Plugins log."""
        raise NotImplementedError

    def on_select(self, item: TreeItem) -> None:
        """The user selected ``item`` (by mouse or keyboard; also :meth:`TreeView.reveal`
        with ``select=True``)."""

    def on_activate(self, item: TreeItem) -> None:
        """``item`` was double-clicked, or Enter was pressed on it (a collapsible item also
        expands / collapses)."""

    def on_expand(self, item: TreeItem) -> None:
        """The user expanded ``item`` (its children are being asked for)."""


class TreeView(abc.ABC):
    """A tree view made with :meth:`PluginContext.tree_view`: in every window a dockable
    pane with the tree (*View* menu, ``plugins.toggle_pane``). Every method must be called
    on the GUI thread. Added in API 1.3.0."""

    @property
    @abc.abstractmethod
    def id(self) -> str:
        """``<plugin name>.<view id>`` — the key of ``plugins.toggle_pane`` and of the
        context menu (``"tree/<plugin name>.<view id>"`` in ``contributes.menus``)."""

    @property
    @abc.abstractmethod
    def title(self) -> str:
        """The pane's caption."""

    @title.setter
    @abc.abstractmethod
    def title(self, value: str) -> None: ...

    @abc.abstractmethod
    def refresh(self, item: TreeItem | str | None = None) -> Pending[None]:
        """Ask the provider again for the children of ``item`` (a :class:`TreeItem` or its
        id; None: the whole tree). The rows stay while the answer comes; then rows with the
        same id keep their place, expanded state, selection and scroll, the expanded ones
        are asked for their children again, collapsed ones when next expanded. Nothing
        happens for an item that is not loaded (or before the tree was ever shown). The
        :class:`Pending` is done once the new children are shown (or their error row; at
        once when nothing was loaded) — e.g. ``tree.refresh(conn).then(lambda _:
        tree.reveal(new_table_path))``."""

    @abc.abstractmethod
    def reveal(
        self, item: TreeItem | str | Sequence[str], *, select: bool = True, expand: bool = True
    ) -> Pending[TreeItem | None]:
        """Show the item in the active window: the pane is shown, its ancestors expanded,
        the row scrolled into view (``select``: and selected, ``expand``: and expanded
        when it is collapsible). ``item``: a :class:`TreeItem` or an id that is loaded, or
        the **path of ids** from a top-level item down to it (``["db1", "db1/public",
        "db1/public/users"]``) — the levels not loaded yet are asked for on the way. The
        :class:`Pending` gives the item once it is shown, or None (not found, no window, a
        newer reveal came first)."""

    @property
    @abc.abstractmethod
    def selection(self) -> TreeItem | None:
        """The selected item in the active window's tree (None: nothing selected)."""

    @abc.abstractmethod
    def set_message(self, text: str | None) -> None:
        """A line of text above the tree (``"Not connected — run SQL: Connect…"``); None
        removes it."""

    @abc.abstractmethod
    def focus(self) -> None:
        """Show the pane in the active window and put the keyboard into the tree."""

    @property
    @abc.abstractmethod
    def visible(self) -> bool:
        """True while the tree is on screen in some window (the pane shown, not behind
        another tab of its dock, the window not minimised)."""

    @abc.abstractmethod
    def on_visible(self, handler: Callable[[bool], None]) -> Disposable:
        """``handler(visible)`` each time :attr:`visible` changes (once things settled,
        only real changes). Added to your subscriptions."""

    @abc.abstractmethod
    def dispose(self) -> None:
        """Remove the view from every window (its place in the layout is kept; it goes
        anyway when the plugin stops)."""
