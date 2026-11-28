"""Import from Sublime Text: settings, key bindings, colour schemes (preview first)."""

from __future__ import annotations

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.ui import settings_import

commands = CommandSet(owner="builtin")


@commands.command("preferences.import_all", title="Preferences: Import from Sublime Text…")
def import_all(ctx: CommandContext) -> None:
    """Import Sublime Text's user preferences (and per-syntax settings), its user key
    bindings and the colour scheme they name. Shows what will be written where — and what
    is skipped and why — before anything is written; existing files are backed up."""
    settings_import.start(ctx.window, ("settings", "keymap"))


@commands.command(
    "preferences.import_settings", title="Preferences: Import Settings from Sublime Text…"
)
def import_settings(ctx: CommandContext) -> None:
    """Import Preferences.sublime-settings and the per-syntax settings files (such as
    Python.sublime-settings) into your settings; the colour scheme they name becomes a
    theme. Preview first."""
    settings_import.start(ctx.window, ("settings",))


@commands.command(
    "preferences.import_keymap", title="Preferences: Import Key Bindings from Sublime Text…"
)
def import_keymap(ctx: CommandContext) -> None:
    """Append your Sublime key bindings (Default (Windows).sublime-keymap) to your keymap,
    translated to our commands and when clauses. Preview first."""
    settings_import.start(ctx.window, ("keymap",))


@commands.command(
    "preferences.import_color_scheme", title="Preferences: Import Colour Scheme from Sublime Text…"
)
def import_color_scheme(ctx: CommandContext, scheme: str | None = None) -> None:
    """Convert a Sublime colour scheme (.sublime-color-scheme or .tmTheme, also from
    .sublime-package files) into a theme and switch to it. Without `scheme` (a resource
    such as "Packages/Color Scheme - Default/Mariana.sublime-color-scheme" or a file name)
    the installed schemes are listed."""
    frame = ctx.window
    if scheme:
        settings_import.start(frame, ("color_scheme",), scheme=scheme)
        return
    settings_import.pick_scheme(
        frame,
        lambda r: frame.run_command("preferences.import_color_scheme", {"scheme": r}, "palette"),
    )
