"""Preview providers and tab toolbars (Plugin API 1.2.0) — re-exported by
:mod:`untitled3000.api`; see :meth:`untitled3000.api.PluginContext.preview_provider` and
:meth:`untitled3000.api.PluginContext.tab_toolbar`. Author guide: ``docs/dev/plugins.md``,
"Preview providers and tab toolbars (API 1.2.0)".

A **preview provider** shows a page of your plugin's ``web/`` folder next to (or below) the
editor of the tabs it applies to — like the editor's Markdown preview, which is one too::

    class Viewer(api.PreviewSession):
        def __init__(self, view, surface):
            self.surface = surface
            self.text_changed(view)

        def text_changed(self, view):          # debounced while typing
            self.surface.post({"model": view.text()})

    ctx.preview_provider("viewer", title="Model", syntaxes=["openscad"],
                         factory=Viewer)

A **tab toolbar** is a row of native controls above the editor of matching tabs::

    bar = ctx.tab_toolbar("sql", globs=["*.sql"], items=[
        api.ToolbarChoice("conn", choices=connections, on_change=use_connection),
        api.ToolbarButton("run", "Run", command="sql_client.run"),
    ])
"""

from __future__ import annotations

import abc
from collections.abc import Callable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from untitled3000.api import View
    from untitled3000.api.web import WebSurface

__all__ = [
    "PreviewFactory",
    "PreviewMode",
    "PreviewPlacement",
    "PreviewSession",
    "TabToolbar",
    "ToolbarButton",
    "ToolbarChoice",
    "ToolbarItem",
    "ToolbarLabel",
    "ToolbarToggle",
]

type PreviewPlacement = Literal["side", "bottom"]
"""``"side"``: editor | preview; ``"bottom"``: the preview below the editor."""

type PreviewMode = Literal["toggle", "always"]
"""``"toggle"``: shown on request (Edit | Preview tabs at the bottom, or together with the
editor); ``"always"``: next to the editor from the start, collapsible."""


class PreviewSession:
    """What your ``factory(view, surface)`` returns for one tab: an object with any of these
    methods (subclass this class, or write your own — every method is optional; the
    defaults do nothing). All are called on the GUI thread; an exception goes to the
    Plugins log. Added in API 1.2.0."""

    def text_changed(self, view: View) -> None:
        """The tab's text changed — debounced (``debounce_ms`` after the last change) and
        only while the preview is shown; once when it is shown again after edits."""

    def saved(self, view: View) -> None:
        """The tab's file was saved."""

    def caret_moved(self, view: View, pos: int) -> None:
        """The caret moved to character offset ``pos`` — at most every 100 ms (the newest
        position), only while the preview is shown."""

    def shown(self) -> None:
        """The preview became visible (the first time right after the factory)."""

    def hidden(self) -> None:
        """The preview was hidden (Edit tab, collapsed, back to the editor alone)."""

    def dispose(self) -> None:
        """The tab closed, the user chose another preview, or your plugin stopped."""


type PreviewFactory = Callable[[View, WebSurface], PreviewSession | Any | None]
"""``factory(view, surface)``: called the first time a tab shows your preview; ``surface``
is the tab's page (:class:`~untitled3000.api.web.WebSurface`: ``post``, ``on_message``,
``state`` …). Return a :class:`PreviewSession` (or None: no notifications)."""


# -- tab toolbars ---------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ToolbarButton:
    """A push button that runs ``command`` (with ``args``) for the tab. ``icon``: an image
    of your plugin (``.png`` / ``.svg``, relative to the plugin folder; shown before the
    label). ``when``: a context-key expression — the button is disabled while it does not
    hold (re-read on :meth:`TabToolbar.update`, when the tab is shown and after a toolbar
    action)."""

    id: str
    label: str
    _: KW_ONLY
    command: str
    args: Mapping[str, Any] | None = None
    icon: str | None = None
    tooltip: str | None = None
    when: str | None = None


@dataclass(frozen=True, slots=True)
class ToolbarChoice:
    """A drop-down list: ``choices`` — a list, or ``fn(view) -> list`` read when the bar is
    built and on :meth:`TabToolbar.update`; ``on_change(view, value)`` when the user picks
    one. ``width``: in pixels (default: fits the choices)."""

    id: str
    _: KW_ONLY
    choices: Sequence[str] | Callable[[View], Sequence[str]]
    on_change: Callable[[View, str], None]
    tooltip: str | None = None
    width: int | None = None


@dataclass(frozen=True, slots=True)
class ToolbarLabel:
    """A text (:meth:`TabToolbar.set_value` changes it per tab)."""

    id: str
    text: str


@dataclass(frozen=True, slots=True)
class ToolbarToggle:
    """A button that stays pressed while ``checked(view)`` is true; a click runs
    ``command`` (then ``checked`` is read again)."""

    id: str
    label: str
    _: KW_ONLY
    command: str
    checked: Callable[[View], bool]
    args: Mapping[str, Any] | None = None
    tooltip: str | None = None


type ToolbarItem = ToolbarButton | ToolbarChoice | ToolbarLabel | ToolbarToggle


class TabToolbar(abc.ABC):
    """A row of controls above the editor of every matching tab
    (:meth:`PluginContext.tab_toolbar`). Added in API 1.2.0."""

    @property
    @abc.abstractmethod
    def id(self) -> str:
        """``<plugin name>.<toolbar id>``."""

    @abc.abstractmethod
    def update(self, view: View | None = None) -> None:
        """Read the items again — callable ``choices``, ``checked``, ``when`` — for the
        tab of ``view`` (None: every tab showing the bar)."""

    @abc.abstractmethod
    def set_value(self, view: View, item_id: str, value: Any) -> None:
        """Set an item for the tab of ``view``: a :class:`ToolbarLabel`'s or a
        :class:`ToolbarButton`'s text (``str``), a :class:`ToolbarChoice`'s selected entry
        (``str``; kept while it is not among the choices), a :class:`ToolbarToggle`'s state
        (``bool``). ``ValueError``: no such item; ``TypeError``: a wrong type."""

    @abc.abstractmethod
    def dispose(self) -> None:
        """Remove the bar from every tab (also when your plugin stops)."""
