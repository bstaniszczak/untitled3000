# Settings

- See every setting with its default and description: [settings reference](reference/settings.md),
  or **Preferences: Open Default Settings**.
- **Preferences: Import from Sublime Text…** brings your Sublime Text preferences, key
  bindings and colour scheme over, with a preview first — see
  [Importing settings from other editors](importing-settings.md).
- Change yours: **Preferences: Open User Settings** (`%APPDATA%\Untitled3000\settings.jsonc`).
  **Saving applies the changes immediately** to all open tabs. A syntax error is shown in the
  status bar (with line and column) and the previous values stay in effect.

## Format

JSON with comments and trailing commas. Settings are grouped in **namespaces**:

```jsonc
{
  "editor": {
    "font_size": 13,
    "rulers": [80, 100],
    "trim_trailing_whitespace_on_save": true,
  },
  "files": { "default_eol": "\n" },
  "theme": "untitled-dark",
}
```

A dotted key at the top level means the same and can be mixed with namespaces:
`{ "editor.font_size": 13 }`. Only keys you set override the defaults — the rest of a
namespace still comes from lower layers.

Settings whose value is an object (e.g. `files.associations`) are replaced **as a whole**
by a higher layer; their own keys may contain dots (`"*.mpy.txt": "python"`).

## Per-syntax settings

```jsonc
{
  "syntax": {
    "python": { "editor": { "rulers": [88] } },
    "markdown": { "editor": { "word_wrap": true, "font_face": "Segoe UI" } },
  },
}
```

or one file per syntax: `%APPDATA%\Untitled3000\syntax\python.jsonc` (same format as a
`"syntax"` entry). Syntax ids: see **View: Set Syntax…** (`python`, `json`, `markdown`,
`yaml`, `toml`, `ini`, `html`, `xml`, `css`, `javascript`, `cpp`, `shell`, `batch`,
`powershell`, `sql`, `makefile`, `diff`, `dockerfile`, `gitignore`, `plain`).
`dockerfile` covers `Dockerfile`, `Containerfile`, `Dockerfile.*` (e.g. `Dockerfile.dev`)
and `*.dockerfile`; compose files are YAML.

## Per-project settings

A project is a folder; the optional file `.untitled/project.json` inside it may contain:

```jsonc
{
  "name": "my-project",
  "exclude": ["node_modules", ".venv"],
  "settings": { "editor": { "tab_size": 2 } },
  "syntax": { "python": { "editor": { "tab_size": 4 } } },
}
```

**Project: Open Project Settings** opens the file (and creates a commented template when it
is missing); saving applies it at once. All keys — also `python`, `terminal`,
`micropython`, `docker` — are listed in [Project configuration](project-json.md).

## Precedence

Lowest to highest:

1. defaults (plus the defaults plugins contribute, under the plugin's name)
2. user settings
3. default per-syntax settings
4. user per-syntax settings
5. project settings
6. project per-syntax settings
7. per-tab toggles (View menu / palette, e.g. *Toggle Word Wrap*; not saved)

Note the order of 2 and 3: a built-in per-syntax default beats your *general* setting. For
example JSON files use `tab_size: 2` even if you set `"editor": {"tab_size": 8}` — set it
under `"syntax": {"json": …}` to change JSON.

## Themes

`"theme": "<name>"` loads `<name>.jsonc` from `%APPDATA%\Untitled3000\themes\` or the
built-in themes (`untitled-dark`). Copy the built-in theme file to start your own; saving a
theme file reloads it. Theme format: [developer notes](../dev/settings-themes.md#themes).
