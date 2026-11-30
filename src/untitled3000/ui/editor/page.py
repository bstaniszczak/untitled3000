"""EditorPage: one notebook page = conflict bar (hidden) + editor view (+ Markdown preview).

The editor lives in a ``wx.SplitterWindow`` so a Markdown tab can show its preview in two
layouts, switched per tab:

* ``tabs`` — a bar at the bottom: *Edit* | *Preview*, one of them shown;
* ``split`` — side by side: editor left, preview right (scrolling together).

Non-Markdown tabs never create the bar's preview; the WebView is created on first show.
The minimap is a separate dockable pane (ui/minimap.py) that follows the active editor.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

import wx

from untitled3000.core.buffer import Buffer
from untitled3000.core.keymap import key_label
from untitled3000.core.settings import Settings
from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.editor.view import EditorView
from untitled3000.ui.fonts import ui_face

if TYPE_CHECKING:
    from untitled3000.ui.preview import MarkdownPreview

Layout = Literal["tabs", "split"]
Shown = Literal["edit", "preview"]


class ConflictBar(wx.Panel):
    """ "File changed on disk" bar shown above a modified editor (never overwrite silently)."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        self.label = wx.StaticText(self, label="")
        self.on_reload: Callable[[], None] | None = None
        self.on_keep: Callable[[], None] | None = None
        self.on_diff: Callable[[], None] | None = None
        s = wx.BoxSizer(wx.HORIZONTAL)
        s.Add(self.label, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        for text, attr, tip in (
            ("Reload", "on_reload", "Discard my changes and load the file from disk"),
            ("Keep mine", "on_keep", "Keep my version; saving will overwrite the disk file"),
            ("Show diff", "on_diff", "Compare the disk file with my version"),
        ):
            b = wx.Button(self, label=text, style=wx.BU_EXACTFIT)
            b.SetToolTip(tip)
            b.Bind(wx.EVT_BUTTON, lambda e, a=attr: (getattr(self, a) or (lambda: None))())
            s.Add(b, 0, wx.ALL, 3)
        self.SetSizer(s)

    def apply_theme(self, theme: Theme) -> None:
        self.SetBackgroundColour(colour(theme.color("conflict_background", "#5a3d12")))
        self.label.SetForegroundColour(colour(theme.color("conflict_foreground", "#ffffff")))


class _Tabs(wx.Control):
    """Owner-drawn bottom tabs (Edit | Preview) in the style of the editor tabs."""

    LABELS: tuple[tuple[Shown, str], ...] = (("edit", "Edit"), ("preview", "Preview"))

    def __init__(self, parent: wx.Window, on_select: Callable[[Shown], None]) -> None:
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS)
        self.on_select = on_select
        self.selected: Shown = "edit"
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

    def DoGetBestSize(self) -> wx.Size:  # pyright: ignore[reportIncompatibleMethodOverride]
        dc = wx.ClientDC(self)
        dc.SetFont(self.font)
        w = sum(dc.GetTextExtent(label)[0] + 29 for _, label in self.LABELS)
        return wx.Size(w, self._h)

    def apply_theme(self, theme: Theme) -> None:
        get = theme.color
        self.c_bg = colour(
            get("tab_inactive_background", get("chrome_background", get("background")))
        )
        self.c_active = colour(get("tab_active_background", get("background")))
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
        for key, label in self.LABELS:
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


class MarkdownBar(wx.Panel):
    """Bottom bar of a Markdown tab: Edit | Preview tabs and the Side-by-side button."""

    def __init__(self, page: EditorPage) -> None:
        super().__init__(page)
        self.page = page
        self.tabs = _Tabs(self, page.show_markdown)
        self.tabs.SetToolTip(
            f"Edit the source / show the rendered Markdown ({key_label('ctrl+k', 'ctrl+v')})"
        )
        self.layout_btn = wx.Button(self, label="Side by side", style=wx.BU_EXACTFIT)
        self.layout_btn.SetToolTip(
            "Editor and preview side by side ⇄ Edit / Preview tabs "
            f"({key_label('ctrl+k', 'ctrl+shift+v')})"
        )
        self.layout_btn.Bind(wx.EVT_BUTTON, lambda e: page.toggle_markdown_layout())
        s = wx.BoxSizer(wx.HORIZONTAL)
        s.Add(self.tabs, 0, wx.EXPAND)
        s.AddStretchSpacer()
        s.Add(self.layout_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        self.SetSizer(s)

    @property
    def focus_target(self) -> wx.Window:
        return self.tabs

    def update(self, layout: Layout, shown: Shown) -> None:
        tabs = layout == "tabs"
        self.tabs.Show(tabs)
        self.tabs.select(shown)
        self.layout_btn.SetLabel("Side by side" if tabs else "Edit / Preview tabs")
        self.Layout()

    def apply_theme(self, theme: Theme) -> None:
        self.SetBackgroundColour(
            colour(theme.color("tab_inactive_background", theme.color("chrome_background")))
        )
        self.tabs.apply_theme(theme)


class EditorPage(wx.Panel):
    def __init__(self, parent: wx.Window, buffer: Buffer, frame: Any = None) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.frame = frame
        self.splitter = wx.SplitterWindow(
            self, style=wx.SP_LIVE_UPDATE | wx.SP_THIN_SASH | wx.SP_NOBORDER
        )
        self.splitter.SetMinimumPaneSize(120)
        self.splitter.SetSashGravity(0.5)
        self.view = EditorView(self.splitter, buffer)
        self.view.page = self
        self.splitter.Initialize(self.view)
        # built on first use: its three buttons + tooltips cost ~10-50 ms per tab
        self._conflict_bar: ConflictBar | None = None
        self.md_bar: MarkdownBar | None = None
        self._bar_queued = False
        self.preview: MarkdownPreview | None = None
        self.md_layout: Layout | None = None  # chosen on the first preview (setting)
        self.md_shown: Shown = "edit"
        self._outer = wx.BoxSizer(wx.VERTICAL)
        self._outer.Add(self.splitter, 1, wx.EXPAND)
        self.SetSizer(self._outer)
        self._theme: Theme | None = None

    def configure(self, settings: Settings, theme: Theme) -> None:
        self._theme = theme
        self.view.configure(settings, theme)
        if self._conflict_bar is not None:
            self._conflict_bar.apply_theme(theme)
        self._sync_markdown()
        if self.md_bar is not None:
            self.md_bar.apply_theme(theme)
        if self.preview is not None:
            self.preview.apply_theme(theme)
        if self.view.on_configured is not None:
            self.view.on_configured(self.view)

    @property
    def conflict_bar(self) -> ConflictBar:
        """The "changed on disk" bar above the editor (created hidden on first use)."""
        if self._conflict_bar is None:
            bar = ConflictBar(self)
            bar.Hide()
            if self._theme is not None:
                bar.apply_theme(self._theme)
            self._outer.Insert(0, bar, 0, wx.EXPAND)
            self._conflict_bar = bar
        return self._conflict_bar

    def show_conflict(self, message: str) -> None:
        self.conflict_bar.label.SetLabel(message)
        self.conflict_bar.Show()
        self.Layout()

    def hide_conflict(self) -> None:
        bar = self._conflict_bar
        if bar is not None and bar.IsShown():
            bar.Hide()
            self.Layout()

    # -- Markdown preview -------------------------------------------------------------------
    @property
    def is_markdown(self) -> bool:
        from untitled3000.ui.preview import is_markdown

        return self.frame is not None and is_markdown(self.view)

    def _sync_markdown(self) -> None:
        """Show the bar for Markdown tabs; a tab that stopped being Markdown shows the editor.

        The bar is built one dispatcher turn after the tab (its first button and tooltip
        cost ~40-60 ms): a restored Markdown tab is editable first."""
        md = self.is_markdown
        if md and self.md_bar is None:
            if not self._bar_queued and self.frame is not None:
                self._bar_queued = True
                self.frame.app.dispatcher.post(self._ensure_md_bar)
            return
        if self.md_bar is not None and self.md_bar.IsShown() != md:
            self.md_bar.Show(md)
            if not md:
                self.show_markdown("edit", layout="tabs")
            self.Layout()

    def _ensure_md_bar(self) -> MarkdownBar | None:
        """The Markdown bar (built now if still missing); None for other tabs."""
        if not self or not self.is_markdown:
            return None
        if self.md_bar is None:
            from untitled3000.core import startup_trace as trace

            with trace.span("md_bar"):
                self.md_bar = MarkdownBar(self)
            if self._theme is not None:
                self.md_bar.apply_theme(self._theme)
            self._outer.Add(self.md_bar, 0, wx.EXPAND)
            self.md_bar.update(self._layout(), self.md_shown)
            self.Layout()
            if self._layout() == "split" and not self.splitter.IsSplit():
                # markdown.preview.layout "side_by_side": open the tab split, not just with
                # the bar in its split state (the preview stayed missing)
                self.show_markdown(self.md_shown)
        return self.md_bar

    def current_layout(self) -> Layout:
        return self._layout()

    def _layout(self) -> Layout:
        if self.md_layout is not None:
            return self.md_layout
        value = "tabs"
        if self.frame is not None:
            value = str(self.frame.app.settings.get("markdown.preview.layout", "tabs"))
        return "split" if value in ("split", "side_by_side") else "tabs"

    def _ensure_preview(self) -> MarkdownPreview:
        if self.preview is None:
            from untitled3000.ui.preview import MarkdownPreview

            self.preview = MarkdownPreview(self.splitter, self.frame, self.view)
            self.preview.Hide()
            if self._theme is not None:
                self.preview.apply_theme(self._theme)
        return self.preview

    def show_markdown(self, shown: Shown, *, layout: Layout | None = None) -> None:
        """Show the editor or the preview (tabs layout), or both (split layout)."""
        if layout is not None:
            self.md_layout = layout
        layout = self._layout()
        self.md_shown = shown
        self._ensure_md_bar()
        sp = self.splitter
        view = self.view
        if layout == "split" and self.is_markdown:
            preview = self._ensure_preview()
            if not sp.IsSplit():
                if sp.GetWindow1() is not view:
                    sp.ReplaceWindow(sp.GetWindow1(), view)
                view.Show()
                preview.Show()
                sp.SplitVertically(view, preview, max(200, sp.GetClientSize().width // 2))
            preview.ensure_built()
            preview.refresh()
            preview.sync_scroll(force=True)
        else:
            want = view
            if shown == "preview" and self.is_markdown:
                want = self._ensure_preview()
            if sp.IsSplit():
                sp.Unsplit(view if want is not view else sp.GetWindow2())
            current = sp.GetWindow1()
            if current is not want:
                sp.ReplaceWindow(current, want)
                current.Hide()
            want.Show()
            if want is not view and self.preview is not None:
                self.preview.ensure_built()
                self.preview.refresh()
                self.preview.sync_scroll(force=True)
                if self.md_bar is not None:
                    # keep keys in our window (WebView2 is another process): Ctrl+K, Ctrl+V
                    self.md_bar.focus_target.SetFocus()
            elif self.IsShownOnScreen():
                view.SetFocus()
        sp.UpdateSize()
        if self.md_bar is not None:
            self.md_bar.update(layout, shown)
        self.Layout()

    def toggle_markdown(self) -> None:
        """Ctrl+K, Ctrl+V: tabs layout → Edit ⇄ Preview; side by side → back to the editor."""
        if self._layout() == "split":
            self.show_markdown("edit", layout="tabs")
        else:
            self.show_markdown("preview" if self.md_shown == "edit" else "edit")

    def toggle_markdown_layout(self) -> None:
        split = self._layout() == "split"
        self.show_markdown("edit" if split else self.md_shown, layout="tabs" if split else "split")

    @property
    def preview_visible(self) -> bool:
        return self.preview is not None and self.preview.IsShown()
