"""A tab's preview (Plugin API 1.2.0 preview providers; docs/dev/markdown-preview.md).

:class:`PagePreview` — one per ``EditorPage`` — shows the preview of the tab's provider
(``ui/editor/preview_registry.py``: the built-in Markdown preview or a plugin's page) next to
or below the editor, implemented once for every provider:

* the **split** (``page.splitter``): ``placement`` ``side`` → editor | preview, ``bottom`` →
  editor above the preview; dragging the sash is remembered as the editor's share;
* the **modes**: ``toggle`` — the bar at the bottom of the tab has *Edit* | *<title>* tabs
  (one of them shown) and a button for the split; ``always`` — split from the start, the
  bar's button (and ``view.toggle_preview_panel``) collapses / expands the preview;
* the **memory** of the tab (``core.previews.PreviewState``: layout, shown, sash, collapsed,
  the page's own state), saved in the session (``ViewState.preview``);
* **laziness**: the bar is built one dispatcher turn after the tab, the content (and its web
  view) the first time the preview is shown while the tab is on screen — never when a file
  is opened in the background;
* the editor's text / caret / scroll / save notifications to the content, the theme;
* **content conditions** (API 1.3.0): a provider that also looks at the text
  (``PreviewProvider.conditional``) is asked once and the answer kept, then asked again
  ``CONTENT_DELAY_MS`` after the last edit and after each save — only while its selectors
  match the tab; the bar comes and goes with the answer;
* **preview-only tabs** (API 1.3.0, ``buffer.preview_only``): the file was never read into
  the (hidden, read-only) editor; the splitter shows the provider's content alone, no bar,
  and the layout commands do nothing. While the provider is not there (its plugin not
  running yet, or gone) the tab says so and offers *Open as Text*.

The transitions themselves are pure (``core/previews.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.keymap import key_label
from untitled3000.core.previews import (
    CONTENT_DELAY_MS,
    Layout,
    PreviewState,
    Shown,
    clamp_sash,
    effective_layout,
    hide,
    layout_info,
    only_parts,
    parse_state,
    parts,
    sash_position,
    sash_ratio,
    state_to_json,
    toggle_layout,
    toggle_panel,
    toggle_preview,
)
from untitled3000.core.previews import show as show_state
from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import ui_face

if TYPE_CHECKING:
    from untitled3000.core.async_bridge import Cancellable
    from untitled3000.ui.editor.page import EditorPage
    from untitled3000.ui.editor.preview_registry import (
        PreviewContent,
        PreviewProvider,
        PreviewRegistry,
    )

MIN_PANE = 120  # px: neither side of a split gets smaller (the splitter's minimum pane size)


class _Tabs(wx.Control):
    """Owner-drawn bottom tabs (Edit | <preview title>) in the style of the editor tabs."""

    def __init__(self, parent: wx.Window, on_select: Callable[[Shown], None]) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS)
        self.on_select = on_select
        self.selected: Shown = "edit"
        self.labels: tuple[tuple[Shown, str], ...] = (("edit", "Edit"), ("preview", "Preview"))
        self._rects: list[tuple[Shown, wx.Rect]] = []
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.font = wx.Font(wx.FontInfo(9).FaceName(ui_face()))
        self.c_bg = wx.Colour("#2b2d30")
        self.c_active = wx.Colour("#1e1f22")
        self.c_fg = wx.Colour("#9da0a8")
        self.c_active_fg = wx.Colour("#e8e8e8")
        self.c_accent = wx.Colour("#4fa6ff")
        self.c_line = wx.Colour("#3c3f45")
        dc = wx.ClientDC(self)
        dc.SetFont(self.font)
        self._h = dc.GetTextExtent("Ag")[1] + 12
        self.SetMinSize(wx.Size(-1, self._h))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_click)

    def set_title(self, title: str) -> None:
        labels: tuple[tuple[Shown, str], ...] = (("edit", "Edit"), ("preview", title))
        if labels != self.labels:
            self.labels = labels
            self.InvalidateBestSize()
            self.Refresh()

    def DoGetBestSize(self) -> wx.Size:  # pyright: ignore[reportIncompatibleMethodOverride]
        dc = wx.ClientDC(self)
        dc.SetFont(self.font)
        w = sum(dc.GetTextExtent(label)[0] + 29 for _, label in self.labels)
        return wx.Size(w, self._h)

    def apply_theme(self, theme: Theme) -> None:
        get = theme.color
        self.c_bg = colour(
            get("tab_inactive_background", get("chrome_background", get("background")))
        )
        self.c_fg = colour(get("tab_inactive_foreground", get("foreground")))
        self.c_active_fg = colour(get("tab_active_foreground", get("foreground")))
        self.c_accent = colour(get("palette_match", get("caret", get("foreground"))))
        self.c_line = colour(get("popup_border", get("indent_guide", get("foreground"))))
        # the active tab continues the editor: same background as the text area
        self.c_active = colour(get("background"))
        self.Refresh()

    def select(self, shown: Shown) -> None:
        if shown != self.selected:
            self.selected = shown
            self.Refresh()

    def _on_paint(self, _evt: wx.PaintEvent) -> None:
        """Tabs hang *from the editor* above them: the active tab has the editor's background
        and no border at the top (it continues the editor), rounded bottom corners and the
        accent line at its bottom; a thin line separates the editor from the rest."""
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(self.c_bg))
        dc.Clear()
        dc.SetFont(self.font)
        gc = wx.GraphicsContext.Create(dc)
        x = 6
        self._rects = []
        active_span: tuple[int, int] | None = None
        tab_h = h - 3  # a small gap below: the tabs hang, they don't sit on the status bar
        for key, label in self.labels:
            tw = dc.GetTextExtent(label)[0] + 28
            rect = wx.Rect(x, 0, tw, tab_h)
            self._rects.append((key, rect))
            active = key == self.selected
            if active:
                active_span = (x, x + tw)
                gc.SetPen(wx.TRANSPARENT_PEN)
                gc.SetBrush(wx.Brush(self.c_active))
                # rounded bottom corners; the top corners go above the control (hidden)
                gc.DrawRoundedRectangle(x, -6, tw, tab_h + 6, 5)
                gc.SetBrush(wx.Brush(self.c_accent))
                gc.DrawRoundedRectangle(x + 4, tab_h - 2, tw - 8, 2, 1)
            dc.SetTextForeground(self.c_active_fg if active else self.c_fg)
            th = dc.GetTextExtent(label)[1]
            dc.DrawText(label, x + 14, (tab_h - th) // 2)
            x += tw + 2
        # the editor's bottom edge, interrupted where the active tab joins it
        dc.SetPen(wx.Pen(self.c_line))
        if active_span is None:
            dc.DrawLine(0, 0, w, 0)
        else:
            dc.DrawLine(0, 0, active_span[0], 0)
            dc.DrawLine(active_span[1], 0, w, 0)

    def _on_click(self, evt: wx.MouseEvent) -> None:
        for key, rect in self._rects:
            if rect.Contains(evt.GetPosition()):
                self.on_select(key)
                return


class PreviewBar(wx.Panel):
    """The bar at the bottom of a tab with a preview: *Edit* | *<title>* and the split
    button (``toggle`` mode), or the title and the collapse button (``always`` mode)."""

    def __init__(self, page: EditorPage, controller: PagePreview) -> None:
        super().__init__(page)
        self.controller = controller
        self.tabs = _Tabs(self, controller.show)
        self.title = wx.StaticText(self, label="")
        self.layout_btn = wx.Button(self, label="Side by side", style=wx.BU_EXACTFIT)
        self.layout_btn.Bind(wx.EVT_BUTTON, self._on_button)
        self._mode = "toggle"
        s = wx.BoxSizer(wx.HORIZONTAL)
        s.Add(self.tabs, 0, wx.EXPAND)
        s.Add(self.title, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 10)
        s.AddStretchSpacer()
        s.Add(self.layout_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        self.SetSizer(s)

    @property
    def focus_target(self) -> wx.Window:
        return self.tabs if self.tabs.IsShown() else self.layout_btn

    def _on_button(self, _evt: wx.CommandEvent) -> None:
        if self._mode == "always":
            self.controller.toggle_panel()
        else:
            self.controller.toggle_layout()

    def update(self, provider: PreviewProvider, state: PreviewState, layout: Layout) -> None:
        self._mode = provider.mode
        toggle_keys = key_label("ctrl+k", "ctrl+v")
        if provider.mode == "always":
            self.tabs.Hide()
            self.title.SetLabel(provider.title)
            self.title.Show()
            word = "Show" if state.collapsed else "Hide"
            self.layout_btn.SetLabel(f"{word} {provider.title}")
            self.layout_btn.SetToolTip(f"Show / hide the {provider.title} panel ({toggle_keys})")
        else:
            tabs = layout == "tabs"
            self.title.Hide()
            self.tabs.set_title(provider.title)
            self.tabs.Show(tabs)
            self.tabs.select(state.shown)
            self.tabs.SetToolTip(f"Edit the source / show the {provider.title} ({toggle_keys})")
            split = "Side by side" if provider.placement == "side" else "Split"
            self.layout_btn.SetLabel(split if tabs else f"Edit / {provider.title} tabs")
            self.layout_btn.SetToolTip(
                f"Editor and {provider.title} together ⇄ Edit / {provider.title} tabs "
                f"({key_label('ctrl+k', 'ctrl+shift+v')})"
            )
        self.Layout()

    def apply_theme(self, theme: Theme) -> None:
        self.SetBackgroundColour(
            colour(theme.color("tab_inactive_background", theme.color("chrome_background")))
        )
        self.title.SetForegroundColour(
            colour(theme.color("tab_inactive_foreground", theme.color("foreground")))
        )
        self.tabs.apply_theme(theme)


MarkdownBar = PreviewBar  # the old name


class _NoPreview(wx.Panel):
    """A preview-only tab whose provider is not there: what to do instead."""

    def __init__(self, page: EditorPage) -> None:
        super().__init__(page.splitter)
        self.page = page
        self.text = wx.StaticText(self, label="", style=wx.ALIGN_CENTRE_HORIZONTAL)
        self.button = wx.Button(self, label="Open as Text")
        self.button.Bind(wx.EVT_BUTTON, self._on_open)
        s = wx.BoxSizer(wx.VERTICAL)
        s.AddStretchSpacer()
        s.Add(self.text, 0, wx.ALIGN_CENTER | wx.ALL, 12)
        s.Add(self.button, 0, wx.ALIGN_CENTER)
        s.AddStretchSpacer(2)
        self.SetSizer(s)

    def set_key(self, key: str) -> None:
        path = self.page.view.buffer.path
        name = path.name if path is not None else "This file"
        plugin = key.partition(".")[0]
        self.text.SetLabel(
            f"{name} is shown by a preview of the plugin {plugin!r} ({key}),\nwhich is not running."
        )
        self.Layout()

    def apply_theme(self, theme: Theme) -> None:
        self.SetBackgroundColour(colour(theme.color("background")))
        self.text.SetForegroundColour(colour(theme.color("foreground")))
        self.Refresh()

    def _on_open(self, _evt: wx.CommandEvent) -> None:
        frame = self.page.frame
        if frame is not None:
            frame.reopen_as_text(self.page.view)


class PagePreview:
    """The preview of one tab (module doc)."""

    def __init__(self, page: EditorPage) -> None:
        self.page = page
        self.state = PreviewState()
        self.provider: PreviewProvider | None = None
        self.content: PreviewContent | None = None
        self.bar: PreviewBar | None = None
        self._bar_queued = False
        self._pending_show = False  # apply once the tab is on screen
        self._version = page.view.change_counter
        self._caret = -1
        self._detach: Callable[[], None] | None = None
        self._disposed = False
        self._last_info: dict[str, Any] | None = None  # what the session heard last
        # content conditions (API 1.3.0): the providers' answers for this tab, kept until
        # the text changes; whether any provider the selectors match asks at all
        self._accepted: dict[PreviewProvider, bool] = {}
        self._conditional = False
        self._cond_version = page.view.change_counter
        self._recheck_timer: Cancellable | None = None
        self._missing: _NoPreview | None = None  # a preview-only tab without its provider
        page.splitter.Bind(wx.EVT_SPLITTER_SASH_POS_CHANGED, self._on_sash)

    # -- the registry -----------------------------------------------------------------------
    @property
    def registry(self) -> PreviewRegistry | None:
        frame = self.page.frame
        return getattr(frame.app, "previews", None) if frame is not None else None

    def alive(self) -> bool:
        return not self._disposed and bool(self.page)

    @property
    def only(self) -> bool:
        """A preview-only tab (API 1.3.0)."""
        return self.page.view.buffer.preview_only is not None

    def _settings(self) -> Any:
        frame = self.page.frame
        return frame.app.settings if frame is not None else None

    def candidates(self) -> list[PreviewProvider]:
        """The providers that apply to the tab (*Choose Preview…*)."""
        reg = self.registry
        if reg is None or not self.page:
            return []
        view = self.page.view
        if self.only:
            own = reg.get(view.buffer.preview_only)
            return [own] if own is not None else []
        return reg.matching(
            syntax=view.buffer.syntax,
            path=view.buffer.path,
            root=getattr(self.page.frame, "project_root", None),
            accept=self._accept,
        )

    # -- content conditions ---------------------------------------------------------------------
    def _accept(self, provider: PreviewProvider) -> bool:
        """A provider's content condition for this tab (asked once, then kept)."""
        if not provider.conditional:
            return True
        self._conditional = True
        ok = self._accepted.get(provider)
        if ok is None:
            ok = self._accepted[provider] = provider.accepts(self.page)
        return ok

    def _content_changed(self) -> None:
        """The text changed: ask the conditional providers again once typing pauses."""
        if not self._conditional or self.page.frame is None:
            return
        if self._recheck_timer is not None:
            self._recheck_timer.cancel()
        self._recheck_timer = self.page.frame.app.dispatcher.call_later(
            CONTENT_DELAY_MS / 1000, self._recheck
        )

    def _recheck(self) -> None:
        self._recheck_timer = None
        if not self.alive():
            return
        self._accepted.clear()
        self.sync()

    def sync(self) -> None:
        """Choose the tab's provider (built, configured, its syntax changed, providers came or
        went) and show its bar; a tab without one shows the editor alone."""
        if self._disposed or not self.page:
            return
        reg = self.registry
        if reg is None:
            return
        if self._detach is None:
            self._detach = reg.attach(self)
        view = self.page.view
        frame = self.page.frame
        if self.only:  # its own provider, whatever else applies
            own = reg.get(view.buffer.preview_only)
            if own is not self.provider or (own is None and self._missing is None):
                self._set_provider(own)
            return
        self._conditional = False  # set again by _accept when a provider asks
        provider = reg.choose(
            syntax=view.buffer.syntax,
            path=view.buffer.path,
            root=getattr(frame, "project_root", None),
            remembered=self.state.provider,
            accept=self._accept,
        )
        if provider is not self.provider:
            self._set_provider(provider)
        elif provider is not None and self.bar is not None:
            self.bar.update(provider, self.current(), self.layout())

    def _set_provider(self, provider: PreviewProvider | None) -> None:
        self._drop_content()
        self.provider = provider
        self._last_info = None
        bar = self.bar
        if provider is None:
            if bar is not None and bar.IsShown():
                bar.Hide()
                self.page.Layout()
            if self.only:
                self._show_missing()
            return
        if bar is None:
            if self.only:  # never show its empty editor, not even until the bar is there
                self.page.view.Hide()
            if not self._bar_queued and self.page.frame is not None:
                self._bar_queued = True
                self.page.frame.app.dispatcher.post(self.ensure_bar)
            return
        bar.Show()
        self.apply(focus=False)

    def ensure_bar(self) -> PreviewBar | None:
        """The bar (built now if still missing); None for tabs without a provider."""
        page = self.page
        if self._disposed or not page or self.provider is None:
            return None
        if self.bar is None:
            from untitled3000.core import startup_trace as trace

            with trace.span("md_bar"):
                self.bar = PreviewBar(page, self)
            if page._theme is not None:
                self.bar.apply_theme(page._theme)
            page._outer.Add(self.bar, 0, wx.EXPAND)
            self.apply(focus=False)
        return self.bar

    # -- state --------------------------------------------------------------------------------
    def current(self) -> PreviewState:
        """The tab's state for its provider (a state remembered for another provider — one
        not registered yet — is kept but not applied)."""
        p = self.provider
        if p is None or self.state.provider in (None, p.key):
            return self.state
        return PreviewState()

    def _set(self, state: PreviewState) -> None:
        p = self.provider
        if p is not None:
            state = replace(state, provider=p.key)
            if self.state.provider not in (None, p.key):
                state = replace(state, state=None)  # another provider's page state
        self.state = state

    def layout(self) -> Layout:
        p = self.provider
        if p is None:
            return "tabs"
        return effective_layout(self.current(), p.mode, p.default_layout(self._settings()))

    def session_state(self) -> dict[str, Any] | None:
        """``ViewState.preview`` (None: nothing to remember)."""
        return state_to_json(self.state)

    def restore(self, raw: Any) -> None:
        """A session's ``ViewState.preview``: kept, and applied when the bar is there."""
        state = parse_state(raw)
        if state is None:
            return
        self.state = state
        self.sync()
        if self.bar is not None:
            self.apply(focus=False)

    def set_page_state(self, value: Any) -> None:
        self.state = replace(self.state, state=value)

    @property
    def visible(self) -> bool:
        c = self.content
        return c is not None and bool(c.window) and c.window.IsShown()

    def info(self) -> dict[str, Any] | None:
        """How the tab shows its provider's preview (``api.PreviewLayoutState`` fields);
        None without a provider."""
        p = self.provider
        if p is None:
            return None
        info = layout_info(self.current(), p.mode, self._default(), only=self.only)
        return {"provider": p.key, **info}

    def _note_layout(self) -> None:
        """After a change: tell the content (the plugin's ``layout_changed``) when what
        :meth:`info` says is new."""
        info = self.info()
        if info == self._last_info:
            return
        before, self._last_info = self._last_info, info
        if before is not None and info is not None and self.content is not None:
            self.content.layout_changed(info)

    # -- commands -----------------------------------------------------------------------------
    def _default(self) -> Layout:
        p = self.provider
        return p.default_layout(self._settings()) if p is not None else "tabs"

    def show(self, shown: Shown, *, layout: Layout | None = None) -> None:
        """Show the editor or the preview (tabs layout), or both (split); ``always``
        providers: ``preview`` expands a collapsed one."""
        p = self.provider
        if p is None or self.only:
            return
        self._set(show_state(self.current(), shown, layout=layout, mode=p.mode))
        self.ensure_bar()
        self.apply()

    def toggle(self) -> bool:
        p = self.provider
        if p is None:
            return False
        if self.only:  # the preview is the tab
            return True
        self._set(toggle_preview(self.current(), p.mode, self._default()))
        self.ensure_bar()
        self.apply()
        return True

    def toggle_layout(self) -> bool:
        """False: not possible (no provider, or an ``always`` provider)."""
        p = self.provider
        if p is None:
            return False
        if self.only:
            return True
        new = toggle_layout(self.current(), p.mode, self._default())
        if new is None:
            return False
        self._set(new)
        self.ensure_bar()
        self.apply()
        return True

    def toggle_panel(self) -> bool:
        p = self.provider
        if p is None:
            return False
        if self.only:
            return True
        self._set(toggle_panel(self.current(), p.mode, self._default()))
        self.ensure_bar()
        self.apply()
        return True

    def choose(self, key: str) -> bool:
        """Show provider ``key`` in this tab (*Choose Preview…*): its preview is shown."""
        provider = next((p for p in self.candidates() if p.key == key), None)
        if provider is None:
            return False
        if provider is not self.provider:
            self.state = PreviewState(provider=key)
            self._set_provider(provider)
        self.show("preview")
        return True

    def plugin_show(self, layout: Layout | None = None) -> bool:
        """A plugin's ``PreviewProvider.show``: the preview shown (expanded), never the
        keyboard focus."""
        p = self.provider
        if p is None:
            return False
        if self.only:  # shown already: it is the tab
            return True
        self._set(show_state(self.current(), "preview", layout=layout, mode=p.mode))
        self.ensure_bar()
        self.apply(focus=False)
        return True

    def plugin_hide(self) -> bool:
        """A plugin's ``PreviewProvider.hide``: back to the editor alone (collapsed);
        False for a preview-only tab (no editor to go back to)."""
        p = self.provider
        if p is None or self.only:
            return False
        self._set(hide(self.current(), p.mode, self._default()))
        self.ensure_bar()
        self.apply(focus=False)
        return True

    def focus_preview(self) -> None:
        """Show the preview (expanded) and put the keyboard focus into it."""
        p = self.provider
        if p is None:
            if self._missing is not None and self._missing.IsShown():
                self._missing.button.SetFocus()
            return
        if not self.only and not parts(self.current(), p.mode, self._default())[1]:
            self.show("preview")
        if self.content is not None and not self.content.focus():
            bar = self.bar
            if bar is not None and bar.IsShown():
                bar.focus_target.SetFocus()

    # -- realising the state ------------------------------------------------------------------
    def apply(self, *, focus: bool = True) -> None:
        """Make the tab show what the state says (then tell the content when its layout
        changed)."""
        try:
            self._apply(focus=focus)
        finally:
            if self.alive():
                self._note_layout()

    def _apply(self, *, focus: bool) -> None:
        p = self.provider
        page = self.page
        if p is None or self.bar is None or self._disposed or not page:
            return
        state = self.current()
        layout = self.layout()
        if self.only:
            editor_on, preview_on = only_parts()
        else:
            editor_on, preview_on = parts(state, p.mode, self._default())
        self.bar.update(p, state, layout)
        if self.only and self.bar.IsShown():
            self.bar.Hide()
        sp = page.splitter
        view = page.view
        if preview_on and self.content is None and not self._seen():
            # never build a preview for a background tab: on its first show
            self._wait_for_show()
            page.Layout()
            return
        if editor_on and preview_on:
            content = self._ensure_content()
            window = content.window
            if not sp.IsSplit():
                if sp.GetWindow1() is not view:
                    sp.ReplaceWindow(sp.GetWindow1(), view)
                view.Show()
                window.Show()
                side = p.placement == "side"
                size = sp.GetClientSize()
                total = size.width if side else size.height
                share = state.sash if state.sash is not None else p.default_sash()
                pos = sash_position(share, total, minimum=MIN_PANE)
                sp.SetSashGravity(share)
                if side:
                    sp.SplitVertically(view, window, pos)
                else:
                    sp.SplitHorizontally(view, window, pos)
                if total <= 0 and page.frame is not None:  # not laid out yet: once it is
                    page.frame.app.dispatcher.post(lambda: self._place_sash(share))
            content.shown()
        else:
            want = view
            if preview_on:
                want = self._ensure_content().window
            if sp.IsSplit():
                sp.Unsplit(sp.GetWindow1() if want is sp.GetWindow2() else sp.GetWindow2())
            current = sp.GetWindow1()
            if current is not want:
                sp.ReplaceWindow(current, want)
                current.Hide()
            want.Show()
            content = self.content
            if want is not view and content is not None:
                content.shown()
                if focus and not content.focus():
                    # keep keys in our window (a web view is another process): Ctrl+K, Ctrl+V
                    self.bar.focus_target.SetFocus()
            else:
                if content is not None:
                    content.hidden()
                if focus and page.IsShownOnScreen():
                    view.SetFocus()
        sp.UpdateSize()
        page.Layout()

    def _place_sash(self, share: float) -> None:
        sp = self.page.splitter if self.alive() else None
        if sp is None or not sp.IsSplit():
            return
        size = sp.GetClientSize()
        total = size.width if sp.GetSplitMode() == wx.SPLIT_VERTICAL else size.height
        if total > 0:
            sp.SetSashPosition(sash_position(share, total, minimum=MIN_PANE))

    def tab_shown(self) -> bool:
        """The tab is the selected one of its group (its preview can be on screen)."""
        return self.alive() and self._seen()

    def _seen(self) -> bool:
        """The tab is the selected one of its tab group (what the notebook shows), not just
        a window that is not hidden. Not whether the frame is on screen yet: a session is
        restored before the window appears, and its shown tabs get no ``EVT_SHOW`` later."""
        page = self.page
        if not page.IsShown():
            return False
        notebook: Any = page.GetParent()  # EditorTabs: the selected page of each group
        if not hasattr(notebook, "visible_pages"):
            return True
        pages: list[Any] = notebook.visible_pages()
        return any(p is page for p in pages)

    def _wait_for_show(self) -> None:
        if not self._pending_show:
            self._pending_show = True
            self.page.Bind(wx.EVT_SHOW, self._on_page_show)

    def _on_page_show(self, evt: wx.ShowEvent) -> None:
        evt.Skip()
        if not evt.IsShown() or not self._pending_show:
            return
        self._pending_show = False
        self.page.Unbind(wx.EVT_SHOW, handler=self._on_page_show)
        frame = self.page.frame
        if frame is not None:  # after the notebook finished showing it
            frame.app.dispatcher.post(lambda: self.apply(focus=False) if self.alive() else None)

    def _ensure_content(self) -> PreviewContent:
        if self.content is None:
            assert self.provider is not None
            self.content = self.provider.create(self.page)
            self._version = self.page.view.change_counter
            theme = self.page._theme
            if theme is not None:
                self.content.apply_theme(theme)
        return self.content

    def _drop_content(self) -> None:
        """Back to the editor alone; the content goes."""
        content, self.content = self.content, None
        page = self.page
        if not page:
            return
        sp = page.splitter
        view = page.view
        if sp.IsSplit():
            sp.Unsplit(sp.GetWindow2() if sp.GetWindow1() is view else sp.GetWindow1())
        if sp.GetWindow1() is not view:
            current = sp.GetWindow1()
            sp.ReplaceWindow(current, view)
            current.Hide()
        if self.only:
            view.Hide()  # never shown: what goes there next replaces it
        else:
            view.Show()
        if content is not None:
            content.hidden()
            content.dispose()
        sp.UpdateSize()

    def _show_missing(self) -> None:
        """A preview-only tab without its provider: say so (and offer the text)."""
        page = self.page
        if not page:
            return
        if self._missing is None:
            self._missing = _NoPreview(page)
            if page._theme is not None:
                self._missing.apply_theme(page._theme)
        self._missing.set_key(page.view.buffer.preview_only or "")
        sp = page.splitter
        if sp.IsSplit():
            sp.Unsplit(sp.GetWindow2())
        current = sp.GetWindow1()
        if current is not self._missing:
            sp.ReplaceWindow(current, self._missing)
            current.Hide()
        self._missing.Show()
        sp.UpdateSize()
        page.Layout()

    def _on_sash(self, evt: wx.SplitterEvent) -> None:
        evt.Skip()
        p = self.provider
        sp = self.page.splitter
        if p is None or self.content is None or not sp.IsSplit():
            return
        size = sp.GetClientSize()
        total = size.width if sp.GetSplitMode() == wx.SPLIT_VERTICAL else size.height
        share = sash_ratio(evt.GetSashPosition(), total)
        if share is not None:
            self._set(replace(self.current(), sash=clamp_sash(share)))
            sp.SetSashGravity(share)

    # -- the editor's notifications -----------------------------------------------------------
    def update(self) -> None:
        """The editor's UI update (text or caret): tell the content what changed."""
        view = self.page.view
        if self._conditional and view.change_counter != self._cond_version:
            self._cond_version = view.change_counter
            self._content_changed()
        content = self.content
        if content is None:
            return
        if view.change_counter != self._version:
            self._version = view.change_counter
            content.text_changed()
        pos = view.GetCurrentPos()
        if pos != self._caret:
            self._caret = pos
            content.caret_moved()

    def scrolled(self) -> None:
        if self.content is not None:
            self.content.scrolled()

    def saved(self, buffer_id: int) -> None:
        if not self.page or self.page.view.buffer.id != buffer_id:
            return
        if self.content is not None:
            self.content.saved()
        if self._conditional:  # the text on disk is what the conditions are about now
            self._recheck()

    def file_changed(self) -> None:
        """A preview-only tab's file changed on disk (or was reloaded)."""
        if self.content is not None:
            self.content.file_changed()

    def apply_theme(self, theme: Theme) -> None:
        if self._missing is not None:
            self._missing.apply_theme(theme)
        if self.bar is not None:
            self.bar.apply_theme(theme)
        if self.content is not None:
            self.content.apply_theme(theme)

    def provider_gone(self, provider: PreviewProvider) -> None:
        """``provider`` was removed (its plugin stopped): back to the editor; the tab's state
        is kept for when it comes back."""
        if self.provider is provider:
            self._drop_content()
            self.provider = None
            self._last_info = None
            if self.bar is not None and self.page:
                self.bar.Hide()
                self.page.Layout()
            if self.only:
                self._show_missing()

    def dispose(self) -> None:
        """The tab is being destroyed."""
        if self._disposed:
            return
        self._disposed = True
        if self._recheck_timer is not None:
            self._recheck_timer.cancel()
            self._recheck_timer = None
        if self._detach is not None:
            self._detach()
        content, self.content = self.content, None
        if content is not None:
            content.dispose(destroy=False)
