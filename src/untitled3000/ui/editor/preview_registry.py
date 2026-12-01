"""Preview providers (Plugin API 1.2.0): who can show a preview in which tab.

:class:`PreviewRegistry` (``app.previews``) holds every provider — the built-in Markdown
preview (:class:`MarkdownProvider`) first, then the plugins' (``ctx.preview_provider``,
``ui/plugins/previews.py``) — and every tab's preview controller
(``ui/editor/previews.PagePreview``), so a provider that comes or goes reaches the open tabs
at once. A provider may also ask for something in the tab's text (a *content condition*,
API 1.3.0: :attr:`PreviewProvider.conditional`, :meth:`PreviewProvider.accepts`); the tab's
controller asks, keeps the answer and asks again after edits and saves. A provider may
open files as a **preview only** (API 1.3.0, :attr:`PreviewProvider.only`): such a tab has
no text in its editor (:meth:`PreviewRegistry.preview_only_for` decides before the file is
read). A provider makes
one :class:`PreviewContent` per tab, the first time the preview of that tab is shown; the
controller owns the split, the bar, the commands and the per-tab memory and drives the
content through the small interface below (no-ops by default).

No wx here (the Markdown content imports its widget when it is created), so the
bookkeeping is tested without windows.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from untitled3000.core.disposable import Disposable
from untitled3000.core.events import BufferSaved
from untitled3000.core.previews import (
    Candidate,
    Layout,
    Mode,
    Placement,
    choose_provider,
    order_providers,
)
from untitled3000.core.providers import Selector, make_selector, selector_matches

if TYPE_CHECKING:
    from pathlib import Path

    from untitled3000.core.theme import Theme

MARKDOWN = "markdown"  # the key of the built-in Markdown preview


class PreviewContent:
    """One tab's preview, made by its provider on first show. ``window`` is the widget the
    tab puts into its splitter (a child of ``page.splitter``)."""

    window: Any = None

    def shown(self) -> None:
        """The preview became visible (also: shown again in a split, refresh it)."""

    def hidden(self) -> None:
        """The preview is no longer visible (the tab still has it)."""

    def text_changed(self) -> None:
        """The tab's text changed (not debounced: the content debounces)."""

    def caret_moved(self) -> None:
        """The tab's caret moved (not throttled: the content throttles)."""

    def scrolled(self) -> None:
        """The editor scrolled."""

    def saved(self) -> None:
        """The tab's file was saved."""

    def layout_changed(self, info: dict[str, Any]) -> None:
        """The tab's layout changed (``PagePreview.info()``, API 1.3.0)."""

    def file_changed(self) -> None:
        """A preview-only tab's file changed on disk (API 1.3.0)."""

    def apply_theme(self, theme: Theme) -> None:
        """The editor theme (or the fonts) changed."""

    def focus(self) -> bool:
        """Put the keyboard focus into the preview; False: it does not take it (the tab's
        bar does, so the editor's keys keep working)."""
        return False

    def dispose(self, *, destroy: bool = True) -> None:
        """The tab closed, the provider went or the tab chose another one. ``destroy``
        False: the window goes with the tab (it is being destroyed)."""


class PreviewController(Protocol):
    """What the registry needs of a tab's controller (``PagePreview``)."""

    def sync(self) -> None: ...

    def provider_gone(self, provider: PreviewProvider) -> None: ...

    def saved(self, buffer_id: int) -> None: ...

    def alive(self) -> bool: ...


class PreviewProvider:
    """A provider: ``key`` (``markdown``, ``<plugin>.<id>``), ``title`` (the bar's tab, the
    *Choose Preview* list), its plugin (``""``: built in), registration order, selector,
    ``placement`` (``side`` / ``bottom``), ``mode`` (``toggle`` / ``always``)."""

    def __init__(
        self,
        key: str,
        title: str,
        *,
        selector: Selector,
        placement: Placement = "side",
        mode: Mode = "toggle",
        plugin: str = "",
        only: Selector | None = None,
    ) -> None:
        self.key = key
        self.only = only  # files opened as a preview only (API 1.3.0)
        self.title = title
        self.selector = selector
        self.placement: Placement = placement
        self.mode: Mode = mode
        self.plugin = plugin
        self.seq = 0  # set by the registry

    @property
    def alive(self) -> bool:
        return True

    @property
    def label(self) -> str:
        """For lists: the title and where it comes from."""
        return self.title if not self.plugin else f"{self.title} ({self.plugin})"

    def default_layout(self, settings: Any) -> Layout:
        """The layout of a tab that has not chosen one."""
        return "tabs"

    def default_sash(self) -> float:
        """The editor's share of a new split."""
        return 0.5 if self.placement == "side" else 0.6

    @property
    def conditional(self) -> bool:
        """The provider also looks at the text (:meth:`accepts`)."""
        return False

    def accepts(self, page: Any) -> bool:
        """The content condition for ``page`` (an ``EditorPage`` the selectors match),
        on the GUI thread; only called when :attr:`conditional`."""
        return True

    def matches(self, *, syntax: str, path: Path | None, root: Path | None) -> bool:
        """The selectors match a tab — also a preview-only file opened as text; a provider
        with preview-only globs and no selectors of its own applies to those files only."""
        if self.opens(path, root):
            return True
        if self.only is not None and self.selector == Selector():
            return False
        return selector_matches(
            self.selector,
            syntax=syntax,
            path=str(path) if path is not None else None,
            root=str(root) if root is not None else None,
            case_sensitive=os.name != "nt",
        )

    def opens(self, path: Path | None, root: Path | None) -> bool:
        """``path`` is one of the files this provider opens as a preview only."""
        if self.only is None or path is None:
            return False
        return selector_matches(
            self.only,
            syntax="",
            path=str(path),
            root=str(root) if root is not None else None,
            case_sensitive=os.name != "nt",
        )

    def create(self, page: Any) -> PreviewContent:
        """The content for ``page`` (an ``EditorPage``), on the GUI thread."""
        raise NotImplementedError


class MarkdownProvider(PreviewProvider):
    """The built-in Markdown preview: the provider abstraction around ``MarkdownPreview``
    (``ui/preview.py``), which keeps its own page, scroll sync, links and task toggles."""

    def __init__(self) -> None:
        super().__init__(
            MARKDOWN, "Preview", selector=make_selector(["markdown"]), placement="side"
        )

    def default_layout(self, settings: Any) -> Layout:
        value = "tabs"
        if settings is not None:
            value = str(settings.get("markdown.preview.layout", "tabs"))
        return "split" if value in ("split", "side_by_side") else "tabs"

    def create(self, page: Any) -> PreviewContent:
        return MarkdownContent(page)


class MarkdownContent(PreviewContent):
    def __init__(self, page: Any) -> None:
        from untitled3000.ui.preview import MarkdownPreview

        self.preview = MarkdownPreview(page.splitter, page.frame, page.view)
        self.preview.Hide()
        self.window = self.preview

    def shown(self) -> None:
        p = self.preview
        if p:
            p.ensure_built()
            p.refresh()
            p.sync_scroll(force=True)

    def text_changed(self) -> None:
        if self.preview:
            self.preview.text_changed()

    def scrolled(self) -> None:
        if self.preview:
            self.preview.sync_scroll()

    def apply_theme(self, theme: Theme) -> None:
        if self.preview:
            self.preview.apply_theme(theme)

    def dispose(self, *, destroy: bool = True) -> None:
        if destroy and self.preview:
            self.preview.Destroy()


class PreviewRegistry:
    """Every provider and every tab's controller (module doc)."""

    def __init__(self, app: Any = None, *, builtin: bool = True) -> None:
        self.app = app
        self.providers: list[PreviewProvider] = []
        self.controllers: list[PreviewController] = []
        self._seq = 0
        self._saved: Disposable | None = None
        if builtin:
            self.add(MarkdownProvider())

    # -- providers ----------------------------------------------------------------------------
    def add(self, provider: PreviewProvider) -> Disposable:
        """Register ``provider`` (its key must be new); the open tabs choose again.
        Disposing of the result removes it: tabs showing it go back to the editor."""
        if any(p.key == provider.key for p in self.providers):
            raise ValueError(f"preview provider {provider.key!r} exists already")
        self._seq += 1
        provider.seq = self._seq
        self.providers.append(provider)
        if provider.plugin:
            self._watch_saves()
        self._resync()

        def remove() -> None:
            if provider not in self.providers:
                return
            self.providers.remove(provider)
            for c in self._live():
                c.provider_gone(provider)
            self._resync()

        return Disposable(remove)

    def get(self, key: str | None) -> PreviewProvider | None:
        return next((p for p in self.providers if p.key == key and p.alive), None)

    def preview_only_for(self, path: Path, root: Path | None) -> str | None:
        """The key of the live provider that opens ``path`` as a preview only (the first
        in *Choose Preview* order), or None: open it as text."""
        found = [p for p in self.providers if p.alive and p.opens(path, root)]
        order = order_providers([Candidate(p.key, p.plugin, p.seq) for p in found])
        return order[0] if order else None

    def matching(
        self,
        *,
        syntax: str,
        path: Path | None,
        root: Path | None,
        accept: Callable[[PreviewProvider], bool] | None = None,
    ) -> list[PreviewProvider]:
        """The live providers for a tab, in the order of *Choose Preview* (built-in first,
        then by plugin name, then registration); ``accept``: the tab's content conditions
        (asked only for providers the selectors match)."""
        found = [
            p
            for p in self.providers
            if p.alive
            and p.matches(syntax=syntax, path=path, root=root)
            and (accept is None or accept(p))
        ]
        order = order_providers([Candidate(p.key, p.plugin, p.seq) for p in found])
        by_key = {p.key: p for p in found}
        return [by_key[k] for k in order]

    def choose(
        self,
        *,
        syntax: str,
        path: Path | None,
        root: Path | None,
        remembered: str | None,
        accept: Callable[[PreviewProvider], bool] | None = None,
    ) -> PreviewProvider | None:
        found = self.matching(syntax=syntax, path=path, root=root, accept=accept)
        key = choose_provider([Candidate(p.key, p.plugin, p.seq) for p in found], remembered)
        return next((p for p in found if p.key == key), None)

    # -- tabs ---------------------------------------------------------------------------------
    def attach(self, controller: PreviewController) -> Callable[[], None]:
        """Keep ``controller`` informed; returns the function that forgets it."""
        self.controllers.append(controller)

        def detach() -> None:
            if controller in self.controllers:
                self.controllers.remove(controller)

        return detach

    def _live(self) -> list[PreviewController]:
        self.controllers = [c for c in self.controllers if c.alive()]
        return list(self.controllers)

    def _resync(self) -> None:
        for c in self._live():
            c.sync()

    def _watch_saves(self) -> None:
        bus = getattr(self.app, "bus", None)
        if self._saved is None and bus is not None:
            self._saved = bus.on(BufferSaved, self._on_saved)

    def _on_saved(self, evt: BufferSaved) -> None:
        for c in self._live():
            c.saved(evt.buffer_id)
