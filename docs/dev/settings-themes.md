# Settings, themes and syntaxes

## Adding a setting

1. Add the key with its default to `data/default_settings.jsonc` in the right namespace, with
   a trailing `// description` on the same line (the generated
   [settings reference](../user/reference/settings.md) is built from these comments; a test
   fails if one is missing). `// --- section ---` lines group keys in the reference.
2. Read it where it is used:
   - in an editor: `view.setting("editor.my_key", default)` — honours per-syntax settings and
     per-tab overrides;
   - elsewhere: `app.settings.get("ns.key", default, syntax=None)`.
3. React to changes: `EditorView.configure()` re-applies everything on `SettingsChanged`; for
   other consumers subscribe on the event bus (`app.bus.on(SettingsChanged, …)`) and check
   `evt.keys` (leaf paths such as `editor.font_size`).
4. Regenerate docs: `uv run python tools/gen_docs.py`.

Model (`core/settings.py`): each layer is a nested tree; `get("a.b.c")` walks it; top-level
dotted keys in files are normalised into the tree (`normalize_tree`). Chain:
default → user → default[syntax] → user[syntax] → project → project[syntax]
(+ view overrides in `EditorView.overrides`). `SettingsLoader` knows the files and reloads the
right layer when one of them is saved (`Application.on_file_saved`). A parse error keeps the
previous layer and is reported.

## Themes

`data/themes/<name>.jsonc` (user themes in `<config>/themes/`):

```jsonc
{
  "name": "Untitled Dark",
  "dark": true,                 // also decides native dark mode with ui.dark_mode = "auto"
  "ui": { "background": "#1e1f22", "selection": "#264f78", … },   // chrome + editor colours
  "scopes": { "comment": { "fg": "#6a9955", "italic": true }, … } // syntax token classes
}
```

- `ui` keys used today: background, foreground, caret, selection, additional_selection,
  line_highlight, gutter_*, fold_*, indent_guide, whitespace, brace_*, ruler, chrome_*,
  tab_*, palette_*, status_*, minimap_viewport, find_highlight, tree_ignored (ignored entries
  in the Files tree), sidebar_* (optional). Missing
  keys fall back to `background`/`foreground` where sensible (`Theme.color(key, fallback)`).
- `scopes`: style = `fg`, `bg`, `bold`, `italic`, `underline`. Dotted scope names fall back
  to their parent (`string.doc` → `string` → `default`).

## Syntaxes and lexers

- `core/syntax.py` — syntax ids, file extensions/names, comment tokens (used for detection,
  per-syntax settings and comment toggling).
- `ui/editor/lexers.py` — for each syntax id: Scintilla lexer constant name, keyword lists,
  lexer properties and a map *Scintilla style constant → theme scope*. Constants are referenced
  by name and resolved with `getattr`, so a constant missing in a wxPython build is skipped.
- Adding a language = a `SyntaxDef` + a `LexerDef` (+ test in `tests/core/test_syntax.py`).

## Shipped data files

`default_keymap.jsonc`, `default_menu.jsonc`, `default_settings.jsonc` and themes are parsed in
`tests/core/test_data_files.py`; `tests/ui/test_smoke.py` checks that every command they
reference exists.

## Editing JSONC files in place (`core/jsonc_edit.py`)

Code that changes a *user's* file (settings, keymap) must keep their comments and layout, so
it never re-serialises the file. `jsonc_edit.parse` builds a span tree (start / end offsets
of every value, key and comma; same syntax as `core/jsonc`), and:

- `set_member(text, ["editor", "font_size"], 13, note=…)` replaces the value everywhere it
  is set (nested, and top-level dotted keys such as `"editor.font_size"`), or inserts it
  into the deepest existing object along the path (a new namespace is written multi-line),
  with `note` as a trailing `// comment`;
- `append_items(text, items, header=…)` adds one-line items at the end of a top-level list.

Inserted lines copy the siblings' indentation, CRLF files stay CRLF, the file's
trailing-comma style is kept. App-owned files keep using `jsonstore` / `jsonc.dumps`.

## Importing settings from other editors (`core/importers/`)

The importer reads Sublime Text's files. User guide (mapping tables):
[Importing settings from other editors](../user/importing-settings.md). All logic is wx-free; `ui/settings_import.py` + `ui/commands/import_cmds.py` are a thin layer.

| Module | Role |
|---|---|
| `resources.py` | `locate()` the data / program folders (env, platform and home are injectable for tests); `scan()` indexes loose files and `.sublime-package` zip members as `Packages/<pkg>/<path>` (bundled zip < installed zip of the same package < loose file); `ResourceIndex.find()` resolves Sublime 4's bare file names; `loads()` = Sublime's JSON (comments, trailing commas, raw tabs in strings) |
| `settings_import.py` | `SETTINGS_MAP` (Sublime key → our dotted key + converter raising `Skip(reason)`), `KNOWN_UNMAPPED` reasons, `syntax_for()` (per-syntax file names → syntax ids) |
| `keymap_import.py` | `convert_key()`, `convert_context()` (→ `when`, raises `Unsupported`), `COMMANDS` (ordered `CommandRule`s: `match` args must be equal, `free` / `defaults` args are tolerated, any other arg makes the rule not apply), `convert_keymap()` (drops duplicates and bindings already in the keymap, names what a binding replaces) |
| `colors.py` | colour values → `Color` (RGBA); `color()` adjusters; `Color.over(bg)` flattens alpha |
| `selector.py` | scope selectors (`,` `|` `-` `&` `()`, descendant paths) → a score `(depth, parts, path length)`; the best score wins, the later rule on ties |
| `color_scheme.py` | `.sublime-color-scheme` / `.tmTheme` → one dict shape; `merge_override()` (a `Packages/User` scheme of the same name); `convert()` → our theme object (`GLOBALS_MAP`, derived chrome colours, `SCOPE_TARGETS` — one representative Sublime scope stack per style of ours, resolved per property); `render_theme()` |
| `plan.py` | `build_plan()` (blocking: run it on the runtime) → `ImportPlan` with one `FileChange` (path, old text, new text, preview lines) per target, skipped items per section, values already in effect, notes; `apply_plan()` re-checks every target against the old text (`PlanConflict`), backs up existing files (`<name>.sublime-backup-<YYYYmmdd-HHMMSS>`) and writes atomically |

Adding a mapping: a row in `SETTINGS_MAP` (the target must exist in
`default_settings.jsonc` — `tests/core/test_import_settings.py` checks it) or in `COMMANDS`
(the target must be a registered command — `tests/core/test_import_keymap.py`), a test case,
and the row in the user guide. A new style in our themes needs a `SCOPE_TARGETS` entry, a new
`ui` key a derived value in `color_scheme._derived` (otherwise it gets a neutral mix of the
scheme's background and foreground; semantic `diagnostic_` / `git_` / `debug_` keys come from
the base theme).

Tests build a small fake installation (`tests/import_fixtures.py`: loose files and zips we
write ourselves) — Sublime's own packages are never copied into the repository (licence);
the converter is read-only against an installed Sublime at runtime.
