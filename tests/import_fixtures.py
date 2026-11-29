"""A small fake Sublime Text installation for the import tests (written by us; nothing of
Sublime's own packages is copied — their licence does not allow it)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from untitled3000.core.importers.resources import platform_name

PREFERENCES = """// user preferences
{
\t"font_size": 13,
\t"font_face": "JetBrains Mono",
\t"rulers": [80, [100, "dotted"]],
\t"translate_tabs_to_spaces": true,
\t"draw_white_space": ["selection"],
\t"trim_trailing_white_space_on_save": "not_on_caret",
\t"color_scheme": "Fancy.sublime-color-scheme",
\t"ignored_packages": ["Vintage"],
\t"folder_exclude_patterns": [".svn"],
\t"word_separators": "./\\\\()\\"'-:,.;<>~!@#$%^&*|+=[]{}`~?\t",
\t"my_plugin_setting": 1,
}
"""

PYTHON_SETTINGS = """{
    "tab_size": 4,
    "rulers": [88],
    "color_scheme": "x.sublime-color-scheme",
}
"""

KEYMAP = """[
    // mine
    { "keys": ["ctrl+alt+keypad_enter"], "command": "run_macro_file",
      "args": {"file": "res://Packages/Default/Add Line Before.sublime-macro"} },
    { "keys": ["ctrl+alt+d"], "command": "find_under_expand" },
    { "keys": ["ctrl+d"], "command": "find_under_expand" },
    { "keys": ["alt+?"], "command": "show_overlay", "args": {"overlay": "command_palette"} },
    { "keys": ["ctrl+k", "ctrl+w"], "command": "close_all" },
    { "keys": ["f6"], "command": "toggle_setting", "args": {"setting": "spell_check"} },
    { "keys": ["tab"], "command": "indent", "context": [
        { "key": "text", "operator": "regex_contains", "operand": "\\\\n" } ] },
    { "keys": ["ctrl+r"], "command": "show_overlay", "args": {"overlay": "goto", "text": "@"},
      "context": [ { "key": "selector", "operand": "source.python, source.js" } ] },
    { "keys": ["ctrl+b"], "command": "build" },
]
"""

USER_SCHEME = {
    "name": "My Scheme",
    "variables": {"bg": "#202020", "fg": "hsl(0, 0%, 90%)"},
    "globals": {
        "background": "var(bg)",
        "foreground": "var(fg)",
        "caret": "#f80",
        "line_highlight": "color(var(fg) alpha(0.1))",
        "selection": "rgba(255, 255, 255, 0.25)",
        "misspelling": "red",
    },
    "rules": [
        {"scope": "comment", "foreground": "#808080", "font_style": "italic"},
        {"scope": "string", "foreground": "#a0e070"},
        {"scope": "keyword - keyword.operator", "foreground": "#ff6080", "font_style": "bold"},
        {"scope": "entity.name.function", "foreground": "#60c0ff"},
    ],
}

FANCY_SCHEME = {
    "name": "Fancy",
    "globals": {"background": "#fafafa", "foreground": "#333333", "accent": "#0066cc"},
    "rules": [{"scope": "string", "foreground": "#008800"}],
}

# a user override of Fancy (Sublime merges it over the packaged scheme)
FANCY_OVERRIDE = {
    "globals": {"caret": "#ff0000"},
    "rules": [{"scope": "comment", "foreground": "#999999"}],
}

TINY_TMTHEME = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>name</key><string>Tiny</string>
  <key>settings</key>
  <array>
    <dict>
      <key>settings</key>
      <dict>
        <key>background</key><string>#000000</string>
        <key>foreground</key><string>#FFFFFF</string>
        <key>lineHighlight</key><string>#FFFFFF20</string>
        <key>selection</key><string>#334455</string>
      </dict>
    </dict>
    <dict>
      <key>name</key><string>Comment</string>
      <key>scope</key><string>comment</string>
      <key>settings</key>
      <dict>
        <key>foreground</key><string>#888888</string>
        <key>fontStyle</key><string>italic underline</string>
      </dict>
    </dict>
  </array>
</dict>
</plist>
"""


def make_install(root: Path, *, keymap: bool = True, user_scheme: bool = True) -> tuple[Path, Path]:
    """``(data_dir, install_dir)`` of a fake installation under ``root``."""
    data = root / "Sublime Text"
    app = root / "Program Files" / "Sublime Text"
    user = data / "Packages" / "User"
    user.mkdir(parents=True)
    (user / "Preferences.sublime-settings").write_text(PREFERENCES, encoding="utf-8")
    (user / "Python.sublime-settings").write_text(PYTHON_SETTINGS, encoding="utf-8")
    (user / "LSP.sublime-settings").write_text('{"clients": {}}', encoding="utf-8")
    if keymap:
        # Windows' (what the logic tests name) and this platform's (what the UI imports)
        for plat in dict.fromkeys(("Windows", platform_name())):
            (user / f"Default ({plat}).sublime-keymap").write_text(KEYMAP, encoding="utf-8")
    if user_scheme:
        (user / "My Scheme.sublime-color-scheme").write_text(
            json.dumps(USER_SCHEME), encoding="utf-8"
        )
    (user / "Fancy.sublime-color-scheme").write_text(json.dumps(FANCY_OVERRIDE), encoding="utf-8")
    installed = data / "Installed Packages"
    installed.mkdir(parents=True)
    with zipfile.ZipFile(installed / "Fancy Theme.sublime-package", "w") as z:
        z.writestr("Fancy.sublime-color-scheme", json.dumps(FANCY_SCHEME))
        z.writestr("README.md", "not a resource")
    bundled = app / "Packages"
    bundled.mkdir(parents=True)
    with zipfile.ZipFile(bundled / "Color Scheme - Test.sublime-package", "w") as z:
        z.writestr("Tiny.tmTheme", TINY_TMTHEME)
    # a bundled package replaced by an installed one of the same name
    with zipfile.ZipFile(bundled / "Fancy Theme.sublime-package", "w") as z:
        z.writestr("Old.sublime-color-scheme", json.dumps(FANCY_SCHEME))
    return data, app
