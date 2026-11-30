# Settings

- See every setting with its default and description: [settings reference](reference/settings.md),
  or **Preferences: Open Default Settings**.
- **Preferences: Import from Sublime Text…** brings your Sublime Text preferences, key
  bindings and colour scheme over, with a preview first — see
  [Importing settings from other editors](importing-settings.md).
- Change yours: **Preferences: Open User Settings** (`%APPDATA%\Untitled3000\settings.jsonc`).
  **Saving applies the changes immediately** to all open tabs. A syntax error is shown in the
  status bar (with line and column) and the previous values stay in effect.
- Keys the editor does not know are **reported, never rejected** — see
  [Settings problems](#settings-problems).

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

Settings whose value is an object (e.g. `files.associations`, `lsp.servers`,
`terminal.profiles`) **merge key by key** with the lower layers, like namespaces: your
`"files.associations": {"*.mpy.txt": "python"}` adds one association and keeps the others,
and `"lsp.servers": {"ruff": {"enabled": false}}` changes one field of one server. Their own
keys may contain dots (`"*.mpy.txt": "python"`). Any other value — a list such as
`editor.rulers` or `claude.prompt_presets`, a string, a number, `null` — replaces the lower
layers' value as a whole.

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

Two themes are built in:

| `"theme"` | |
|---|---|
| `"untitled-dark"` (default), or `"dark"` | dark editor and chrome |
| `"untitled-light"`, or `"light"` | white editor, light grey chrome — the same colour roles as the dark theme (keywords blue, strings red, comments green …), readable contrast throughout |

```jsonc
{ "theme": "light" }
```

The theme applies at once to the editor, the tab bar, the panes, the minimap, the
terminal (with a light set of ANSI colours), the Markdown preview, the Docker and Code
Review panes. With `ui.dark_mode` `"auto"` (default) the native controls — scroll bars,
buttons, menus, dialogs, the title bar — follow the theme too, at once in both directions.
On Windows set to light while the Windows colour mode is dark, the menu bar itself stays
dark until a restart (`ui.dark_mode` `"off"` from the start gives a light one).

`"theme": "<name>"` also loads your own `<name>.jsonc` from
`%APPDATA%\Untitled3000\themes\`. Copy a built-in theme file to start one; saving a theme
file reloads it. A name that is not found is reported like other
[settings problems](#settings-problems) (*theme `foo` not found — available: …*) and the
default theme is used. Theme format: [developer notes](../dev/settings-themes.md#themes).

Selections: `selection` while the editor has the focus, `selection_inactive` when the focus
is elsewhere (a pane, the sidebar, another application) — except in the find panel, where
the current match keeps the focused colour. Selected text is drawn in
`selection_foreground`; remove that key from your theme to keep the syntax colours inside
selections.

## Settings problems

A key the editor does not know does nothing — so the editor checks your settings files and
tells you. After startup, after saving a settings file and when a project opens, it looks at
the user settings, `syntax\*.jsonc` and the project's `.untitled/project.json`:

- **a key that is not a setting** — with the right place when the same key exists elsewhere:
  `` `editor.markdown` is not a setting — did you mean the top-level `markdown` section?
  (`editor.markdown.preview.layout` → `markdown.preview.layout`) ``; or a close spelling:
  `` `editor.font_sise` … did you mean `editor.font_size`? ``;
- **a value of the wrong type** where the default makes it clear (`"12"` for a number,
  `"true"` for `true`, a number for a section);
- **a theme that does not exist** (the default theme is used meanwhile);
- an unknown syntax id under `"syntax"`, a key set twice in the same object (only the
  later one is read), a section of `project.json` that belongs inside its `"settings"`.

They appear in the **Problems** pane (source *settings*) and, while the file is open, as
squiggles on the key (**Ctrl+K, Ctrl+I** at the caret shows the message). A status-bar
notice *"settings: 3 problems — click to see"* opens the Problems pane. Nothing is
blocked: the valid keys of the file apply as usual.

Open sections are not checked key by key: `files.associations`, every `env`, the names under
`lsp.servers` and `terminal.profiles` (their entries are checked against the known fields),
a server's own `settings` / `initialization_options`, and the sections of installed plugins.
