"""Preferences: open settings/keymap files (saving them hot-reloads)."""

from __future__ import annotations

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.ui.app import USER_KEYMAP_TEMPLATE, USER_SETTINGS_TEMPLATE

commands = CommandSet(owner="builtin")


@commands.command("preferences.open_user_settings", title="Preferences: Open User Settings")
def open_user_settings(ctx: CommandContext) -> None:
    """Open your settings file; saving applies it immediately."""
    app = ctx.app
    ctx.window.open_file(app.ensure_user_file(app.paths.user_settings, USER_SETTINGS_TEMPLATE))


@commands.command("preferences.open_default_settings", title="Preferences: Open Default Settings")
def open_default_settings(ctx: CommandContext) -> None:
    """Open the default settings (read them, override in user settings)."""
    ctx.window.open_file(ctx.app.data_dir / "default_settings.jsonc")


@commands.command("preferences.open_user_keymap", title="Preferences: Open User Keymap")
def open_user_keymap(ctx: CommandContext) -> None:
    """Open your key bindings file; saving applies it immediately."""
    app = ctx.app
    ctx.window.open_file(app.ensure_user_file(app.paths.user_keymap, USER_KEYMAP_TEMPLATE))


@commands.command("preferences.open_default_keymap", title="Preferences: Open Default Keymap")
def open_default_keymap(ctx: CommandContext) -> None:
    """Open the default key bindings (read them, override in the user keymap)."""
    ctx.window.open_file(ctx.app.data_dir / "default_keymap.jsonc")


@commands.command(
    "preferences.reload", title="Preferences: Reload Settings, Keymap and Theme", kind="application"
)
def reload_all(ctx: CommandContext) -> None:
    """Reload settings, keymap and theme from disk."""
    app = ctx.app
    app.load_settings()
    app.load_keymap()
    app.load_theme()
    from untitled3000.core.events import SettingsChanged

    app.bus.emit(SettingsChanged(frozenset({"theme"})))
    for w in app.windows:
        w.rebuild_menus()
    app.flash("Preferences reloaded")
