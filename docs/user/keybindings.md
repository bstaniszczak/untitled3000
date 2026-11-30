# Key bindings

All shortcuts are entries in a **keymap**: *keys → command (+ args) when (condition)*.
Defaults ship with the editor; your own keymap overrides them.

- See the defaults: **Preferences: Open Default Keymap**, or the generated
  [default key bindings](reference/keybindings.md).
- Edit yours: **Preferences: Open User Keymap** (`%APPDATA%\Untitled3000\keymap.jsonc`).
  **Saving the file applies it immediately**; errors appear in the status bar and the old
  keymap stays active. Menus update to show the new shortcuts.
- Your Sublime Text key bindings can be imported: **Preferences: Import Key Bindings from
  Sublime Text…** ([Importing settings from other editors](importing-settings.md#key-bindings)).
- Find the command you want in the [command reference](reference/commands.md) (or in the
  palette — the title there is the command's *title*; the reference gives its *id*).

## Format

The file is a JSON list (comments `//`, `/* */` and trailing commas allowed):

```jsonc
[
  // a single key
  { "keys": ["ctrl+shift+s"], "command": "file.save_all" },

  // a chord: press Ctrl+K, release, then Ctrl+W
  { "keys": ["ctrl+k", "ctrl+w"], "command": "file.close_all" },

  // a command with arguments
  { "keys": ["alt+0"], "command": "view.select_tab", "args": { "index": 9 } },

  // only in some situations
  { "keys": ["ctrl+r"], "command": "view.set_syntax", "args": { "syntax": "python" },
    "when": "editor_focus && syntax == 'plain'" },
]
```

### Keys

- Written lowercase, joined with `+`: modifiers first — `ctrl`, `alt`, `shift`, `super`
  (order doesn't matter, it is normalised), then one key. On **macOS** `ctrl` is the
  Command (⌘) key and `alt` the Option (⌥) key, so the same bindings work there
  ([Keys on macOS](install.md#keys-on-macos)); `super` is the Windows / Meta key on Linux.
- Keys: letters `a`–`z`, digits `0`–`9`, `f1`–`f24`, `enter`, `escape` (`esc`), `tab`,
  `space`, `backspace`, `delete`, `insert`, `home`, `end`, `pageup`, `pagedown`, `up`,
  `down`, `left`, `right`, and punctuation as typed **without Shift**: `/` `\` `[` `]` `;`
  `'` `,` `.` `-` `=` `` ` ``. Aliases: `plus` (`+`), `minus`, `comma`, `period`, `slash`,
  `backslash`, `pgup`, `pgdn`, `del`, `ins`, `return`.
- Shift with punctuation: write the unshifted key, e.g. `ctrl+shift+/` (not `ctrl+?`).
- Numpad digits/operators map to the same names as the main keys.

### Chords

`"keys": ["ctrl+k", "ctrl+d"]` — after the first key the status bar shows
*"Ctrl+K was pressed. Waiting for second key..."*; **Escape** cancels; an unbound second key
shows *"(Ctrl+K, X) is not a command"*.

### `when` clauses

A small expression language over **context keys** (full list in the
[reference](reference/keybindings.md#context-keys-for-when-clauses)):

- `editor_focus`, `!sidebar_focus`, `a && b`, `a || b`, parentheses
- comparisons with `==` / `!=` against `'strings'`, numbers, `true` / `false`:
  `syntax == 'python'`; as in JSON, `true` and `false` are not numbers (`flag == 1` is false
  when `flag` is `true`), and a missing key is equal to none of them
- keys of installed plugins, always named after the plugin (`vim.mode == 'normal'`): your
  own bindings can use them too — each plugin's README lists its keys

If a key has several bindings, the **last matching one wins**: the user keymap comes after
the defaults, and later entries in a file come after earlier ones. A binding whose `when`
is false is skipped, so the key falls through to the next binding — or to the widget (e.g.
`ctrl+c` in the find field copies text there, because the editor binding has
`"when": "editor_focus"`).

The **MicroPython REPL** pane is a terminal: while it has the focus, typing, Enter, arrows,
Tab, Ctrl+C / Ctrl+D / Ctrl+E and its copy / paste keys go to the pane before the key map
(F-keys, Escape, `Ctrl+K` chords and the other Ctrl / Alt shortcuts stay global; details in
[MicroPython](micropython.md#the-repl-pane)). Use `repl_focus` in a `when` clause to bind
keys only there.

### Overriding and disabling

- To move a command to another key, add a binding for the new key (the default stays unless
  you also rebind the old key).
- To make a key do nothing in the editor, bind it to a command that does nothing in that
  context, e.g. `{ "keys": ["ctrl+d"], "command": "editor.focus", "when": "editor_focus" }`.
  (A dedicated "unbind" syntax may come later.)
- A single-key binding in your keymap beats a default chord that starts with it (e.g. binding
  `ctrl+k` alone disables all default `Ctrl+K, …` chords).

### Polish characters (AltGr)

On Windows **AltGr = Ctrl+Alt**. The editor recognises AltGr (right Alt) and never treats
AltGr+letter as a shortcut, so `ą ę ś ł ż ź ć ń ó` always type. Avoid binding
`ctrl+alt+<letter>` if you want to use it with the *left* Alt — it works, but it is easy to
confuse with AltGr letters.
