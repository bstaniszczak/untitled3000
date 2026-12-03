"""The menu bar of a window, generated from ``default_menu.jsonc`` and the commands.

One :class:`MenuController` per window (``MainFrame.menus``): it builds the menu bar (the
subsystems' and the plugins' entries included), maps menu item ids to command ids and keeps
the enabled / checked state of the items current while a menu is open. Every window that has
a menu bar can own one.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import jsonc
from untitled3000.core.keymap import format_keys
from untitled3000.core.plugin_manifest import order_menus
from untitled3000.ui.deferred import post_alive

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

# Appended to the shortcut text of menu labels so wx never parses it as an accelerator
# (keys go through our keymap). A zero-width space: U+2060 (word joiner) was drawn as a
# visible "·" in the owner-drawn dark-mode menus on Windows.
SHORTCUT_GUARD = chr(0x200B)


class MenuController:
    """Builds the window's menu bar and runs its items as commands."""

    def __init__(self, window: MainFrame) -> None:
        self.window = window
        self.ids: dict[int, str] = {}  # menu item id -> command id
        window.Bind(wx.EVT_MENU, self.on_menu)
        window.Bind(wx.EVT_MENU_OPEN, self.on_menu_open)

    def build(self) -> None:
        window = self.window
        try:
            spec = jsonc.load(window.app.data_dir / "default_menu.jsonc")
        except (OSError, ValueError) as e:
            window.show_error(f"Menu error: {e}")
            return
        spec = window.ext.extend_menu(spec)  # menu entries of the subsystems
        plugins = getattr(window.app, "plugins", None)
        if plugins is not None:
            spec = plugins.contributions.extend_menu(spec)  # menu entries from plugin manifests
        spec = order_menus(spec)  # … always before Preferences and Help
        bar = wx.MenuBar()
        self.ids.clear()
        with wx.LogNull():  # shortcut text is deliberately unparseable (no accelerators)
            for top in spec:
                if window.ext.menu_hidden(str(top.get("caption", ""))):
                    continue  # e.g. Claude while claude.enabled hides the integration
                menu = wx.Menu()
                for item in top.get("children", []):
                    if item == "-":
                        menu.AppendSeparator()
                        continue
                    self._append_item(menu, item)
                bar.Append(menu, top["caption"])
        old = window.GetMenuBar()
        window.SetMenuBar(bar)
        if wx.Platform == "__WXMAC__":
            # macOS has one menu bar at the top of the screen: a floating editor window has
            # none of its own, so this one stays shown while it is active (its items run
            # in the active window's context, ui/floating_window.py)
            wx.MenuBar.MacSetCommonMenuBar(bar)
        if old is not None:
            old.Destroy()

    def _append_item(self, menu: wx.Menu, item: dict[str, Any]) -> None:
        app = self.window.app
        cid = item["command"]
        args = item.get("args", {})
        info = app.registry.get(cid)
        if info is None:
            log.warning("menu references unknown command %s", cid)
            return
        label = item.get("caption") or info.short_title or cid
        keys = app.keymap.keys_for(cid, args)
        if keys:
            # Trailing word joiner makes the *key* unrecognisable, so wx drops the whole
            # accelerator. (A joiner before a modifier is worse: wx ignores just the modifier
            # and registers the bare key — typing "x" would trigger Cut.)
            label = f"{label}\t{format_keys(keys)}{SHORTCUT_GUARD}"
        wid = wx.NewIdRef()
        kind = wx.ITEM_CHECK if info.is_checked is not None else wx.ITEM_NORMAL
        menu.Append(wid, label, info.description or "", kind)
        self.ids[int(wid)] = cid

    def on_menu(self, evt: wx.CommandEvent) -> None:
        window = self.window
        cid = self.ids.get(evt.GetId())
        if cid is None:
            evt.Skip()
            return
        post_alive(window.app.dispatcher, window, window.run_command, cid, None, "menu")

    def on_menu_open(self, evt: wx.MenuEvent) -> None:
        window = self.window
        menu = evt.GetMenu()
        if menu is None:
            return
        registry = window.app.registry
        ctx = window.command_context("menu")
        for item in menu.GetMenuItems():
            cid = self.ids.get(item.GetId())
            if cid is None:
                continue
            info = registry.get(cid)
            if info is None:
                continue
            item.Enable(registry.is_available(info, ctx))
            if item.IsCheckable():
                item.Check(registry.is_checked(cid, ctx))
