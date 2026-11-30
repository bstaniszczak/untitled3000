"""Tab toolbars above the editor (Plugin API 1.2.0 ``ctx.tab_toolbar``): the widgets.

* :class:`PageToolbars` — one per ``EditorPage`` (``page.toolbars``): which registered
  toolbars (``app.tab_toolbars``, ``ui/editor/toolbar_registry.py``) apply to the tab; their
  panels are built one dispatcher turn after a change (never while a tab is created) and
  sit between the conflict bar and the editor.
* :class:`TabToolbarPanel` — one row of native controls for one toolbar: ``wx.Button``
  (``ToolbarButton``: runs a command, disabled while its ``when`` does not hold),
  ``wx.Choice`` (``ToolbarChoice``), ``wx.StaticText`` (``ToolbarLabel``), ``wx.ToggleButton``
  (``ToolbarToggle``). Values come from the toolbar (``value`` per tab, callable
  ``choices`` / ``checked``) on :meth:`TabToolbarPanel.refresh`: when built, when the tab is
  shown, after one of its actions, on ``TabToolbar.update`` and when context keys change.
  Tab moves through the controls; Escape returns to the editor. Themed with the editor's
  chrome colours.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx

from untitled3000 import api
from untitled3000.core.theme import Theme
from untitled3000.core.when import evaluate
from untitled3000.ui.editor.styling import colour

if TYPE_CHECKING:
    from untitled3000.ui.editor.page import EditorPage
    from untitled3000.ui.editor.toolbar_registry import TabToolbars, ToolbarEntry

ICON_SIZE = 16


class TabToolbarPanel(wx.Panel):
    def __init__(self, page: EditorPage, entry: Any) -> None:
        super().__init__(page, style=wx.TAB_TRAVERSAL | wx.BORDER_NONE)
        self.page = page
        self.entry = entry
        self.controls: dict[str, tuple[Any, wx.Window]] = {}
        self._labels: list[wx.StaticText] = []
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        for item in entry.items:
            ctrl = self._make(item)
            if ctrl is None:
                continue
            self.controls[item.id] = (item, ctrl)
            flag = wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.LEFT
            sizer.Add(ctrl, 0, flag, 3)
        sizer.AddSpacer(4)
        self.SetSizer(sizer)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self._detach: Callable[[], None] = entry.attach_panel(self)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self.refresh()

    # -- building ----------------------------------------------------------------------------
    def _make(self, item: Any) -> wx.Window | None:
        if isinstance(item, api.ToolbarButton):
            b = wx.Button(self, label=item.label, style=wx.BU_EXACTFIT)
            icon = self.entry.icon(item)
            if icon is not None:
                bundle = _bundle(icon)
                if bundle is not None:
                    b.SetBitmap(bundle)
            b.Bind(wx.EVT_BUTTON, lambda _e, it=item: self._run(it.command, it.args))
            if item.tooltip:
                b.SetToolTip(item.tooltip)
            return b
        if isinstance(item, api.ToolbarChoice):
            width = item.width if item.width is not None else -1
            c = wx.Choice(self, size=wx.Size(width, -1))
            c.Bind(wx.EVT_CHOICE, lambda _e, it=item, ctrl=c: self._chosen(it, ctrl))
            if item.tooltip:
                c.SetToolTip(item.tooltip)
            return c
        if isinstance(item, api.ToolbarLabel):
            label = wx.StaticText(self, label=item.text)
            self._labels.append(label)
            return label
        if isinstance(item, api.ToolbarToggle):
            t = wx.ToggleButton(self, label=item.label, style=wx.BU_EXACTFIT)
            t.Bind(wx.EVT_TOGGLEBUTTON, lambda _e, it=item: self._run(it.command, it.args))
            if item.tooltip:
                t.SetToolTip(item.tooltip)
            return t
        return None

    # -- values ------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Read every item again for this tab."""
        if not self or not self.page:
            return
        keys: dict[str, Any] | None = None
        for item_id in self.controls:
            item = self.controls[item_id][0]
            if isinstance(item, api.ToolbarButton) and item.when:
                if keys is None:
                    keys = self._context()
                self._apply(item_id, keys)
            else:
                self._apply(item_id, None)
        self.Layout()

    def refresh_item(self, item_id: str) -> None:
        if self and item_id in self.controls:
            self._apply(item_id, None)
            self.Layout()

    def _context(self) -> dict[str, Any]:
        frame = self.page.frame
        try:
            return frame.context_keys() if frame is not None else {}
        except Exception:
            return {}

    def _apply(self, item_id: str, keys: dict[str, Any] | None) -> None:
        item, ctrl = self.controls[item_id]
        ed = self.page.view
        value = self.entry.value(ed, item_id)
        if isinstance(item, api.ToolbarButton):
            assert isinstance(ctrl, wx.Button)
            label = value if isinstance(value, str) else item.label
            if ctrl.GetLabel() != label:
                ctrl.SetLabel(label)
            if item.when and keys is not None:
                ctrl.Enable(evaluate(item.when, keys))
        elif isinstance(item, api.ToolbarChoice):
            assert isinstance(ctrl, wx.Choice)
            choices = list(self.entry.choices(item, ed))
            if list(ctrl.GetItems()) != choices:
                ctrl.Set(choices)
                if item.width is None:
                    ctrl.InvalidateBestSize()
            if isinstance(value, str) and value in choices:
                ctrl.SetSelection(choices.index(value))
        elif isinstance(item, api.ToolbarLabel):
            assert isinstance(ctrl, wx.StaticText)
            text = value if isinstance(value, str) else item.text
            if ctrl.GetLabel() != text:
                ctrl.SetLabel(text)
        elif isinstance(item, api.ToolbarToggle):
            assert isinstance(ctrl, wx.ToggleButton)
            on = value if isinstance(value, bool) else self.entry.checked(item, ed)
            if ctrl.GetValue() != on:
                ctrl.SetValue(on)

    # -- actions -----------------------------------------------------------------------------
    def _run(self, command: str, args: Any) -> None:
        page = self.page
        frame = page.frame
        if frame is None:
            return
        if frame.active_view() is not page.view:
            frame.focus_view(page.view)  # the command is for this tab
        self.entry.forget_toggles(page.view)
        frame.run_command(command, dict(args or {}), "toolbar")
        if self:
            self.refresh()

    def _chosen(self, item: Any, ctrl: wx.Choice) -> None:
        i = ctrl.GetSelection()
        if i == wx.NOT_FOUND:
            return
        self.entry.changed(item, self.page.view, ctrl.GetString(i))
        if self:
            self.refresh()

    def _on_key(self, evt: wx.KeyEvent) -> None:
        if evt.GetKeyCode() == wx.WXK_ESCAPE and self.page:
            self.page.view.SetFocus()
            return
        evt.Skip()

    def _on_destroy(self, evt: wx.WindowDestroyEvent) -> None:
        evt.Skip()
        if evt.GetEventObject() is self:
            self._detach()

    def apply_theme(self, theme: Theme) -> None:
        get = theme.color
        self.SetBackgroundColour(
            colour(get("tab_inactive_background", get("chrome_background", get("background"))))
        )
        fg = colour(get("tab_inactive_foreground", get("foreground")))
        for label in self._labels:
            label.SetForegroundColour(fg)
        self.Refresh()


def _bundle(path: Any) -> wx.BitmapBundle | None:
    size = wx.Size(ICON_SIZE, ICON_SIZE)
    try:
        if str(path).lower().endswith(".svg"):
            bundle = wx.BitmapBundle.FromSVGFile(str(path), size)
        else:
            bundle = wx.BitmapBundle.FromBitmap(wx.Bitmap(str(path), wx.BITMAP_TYPE_PNG))
    except Exception:
        return None
    return bundle if bundle.IsOk() else None


class PageToolbars:
    """The tab toolbars of one tab (module doc)."""

    def __init__(self, page: EditorPage) -> None:
        self.page = page
        self.panels: dict[str, TabToolbarPanel] = {}
        self._queued = False
        self._detach: Callable[[], None] | None = None
        self._disposed = False
        self._show_bound = False

    @property
    def registry(self) -> TabToolbars | None:
        frame = self.page.frame
        return getattr(frame.app, "tab_toolbars", None) if frame is not None else None

    def alive(self) -> bool:
        return not self._disposed and bool(self.page)

    def _wanted(self) -> list[ToolbarEntry]:
        reg = self.registry
        if reg is None or not reg.entries:
            return []
        view = self.page.view
        return reg.matching(
            syntax=view.buffer.syntax,
            path=view.buffer.path,
            root=getattr(self.page.frame, "project_root", None),
        )

    def sync(self) -> None:
        """Configure / toolbars came or went: build or drop panels on the next turn."""
        if self._disposed or not self.page:
            return
        reg = self.registry
        if reg is None:
            return
        if self._detach is None:
            self._detach = reg.attach(self)
        if not reg.entries and not self.panels:
            return
        wanted = [e.key for e in self._wanted()]
        if wanted == list(self.panels) or self._queued:
            return
        self._queued = True
        self.page.frame.app.dispatcher.post(self._build)

    def _build(self) -> None:
        self._queued = False
        page = self.page
        if self._disposed or not page:
            return
        wanted = self._wanted()
        keys = [e.key for e in wanted]
        changed = False
        for key in [k for k in self.panels if k not in keys]:
            panel = self.panels.pop(key)
            page._outer.Detach(panel)
            panel.Destroy()
            changed = True
        for entry in wanted:
            if entry.key in self.panels:
                continue
            panel = TabToolbarPanel(page, entry)
            if page._theme is not None:
                panel.apply_theme(page._theme)
            self.panels[entry.key] = panel
            changed = True
        if changed:
            index = self._splitter_index()
            for panel in self.panels.values():
                if page._outer.GetItem(panel) is None:
                    page._outer.Insert(index, panel, 0, wx.EXPAND)
                    index += 1
            self._bind_show()
            page.Layout()

    def _splitter_index(self) -> int:
        page = self.page
        for i, child in enumerate(page._outer.GetChildren()):
            if child.GetWindow() is page.splitter:
                return i
        return 0

    def _bind_show(self) -> None:
        if not self._show_bound and self.panels:
            self._show_bound = True
            self.page.Bind(wx.EVT_SHOW, self._on_show)

    def _on_show(self, evt: wx.ShowEvent) -> None:
        evt.Skip()
        if evt.IsShown():
            self.refresh()

    def refresh(self) -> None:
        for panel in list(self.panels.values()):
            if panel:
                panel.refresh()

    def entry_gone(self, entry: ToolbarEntry) -> None:
        panel = self.panels.pop(entry.key, None)
        if panel is not None and self.page:
            self.page._outer.Detach(panel)
            panel.Destroy()
            self.page.Layout()

    def apply_theme(self, theme: Theme) -> None:
        for panel in self.panels.values():
            if panel:
                panel.apply_theme(theme)

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        if self._detach is not None:
            self._detach()
