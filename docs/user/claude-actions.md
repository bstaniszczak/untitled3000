# Claude actions: ask Claude Code about the code at the caret

Claude Code runs in the editor's integrated terminal (the real `claude` command line
tool, logged in with your own account — the editor stores no tokens). The **Claude
actions** send it a question about the code you are looking at, without copying names
and line numbers by hand: right-click a function, pick *Claude ▸ Explain this*, and the
question arrives in Claude Code's prompt together with the file and the lines it is about.

## Before you start

Start Claude Code in the terminal of the project first. When it is not running, every
Claude action says so in the status bar — *Start Claude Code in the terminal first* —
and, when the terminal can start it, a click on that message does.

## What "the code at the caret" is

Every action is about one piece of code, decided when you run it:

1. **the selection**, when you have one (the function or class around it is named too);
2. else the innermost **function, method or class** containing the caret — from the
   language server's document symbols ([Code intelligence](language-servers.md)), or,
   without a server, from the editor's own outline of Python files (in Markdown: the
   **section** under the caret);
3. else **the caret's line**.

A right-click first moves the caret to the clicked spot (unless you click inside the
selection), so right-clicking a function's body is enough.

## The Claude menu

Right-click in a file (saved on disk — Claude Code refers to files by their path) →
**Claude**:

| Entry | Does |
|---|---|
| **Explain this** | "Explain what the method `Shape.area` in shapes/geometry.py (lines 12-30) does and how it works." |
| **Where is it used** | asks for the call sites in the project |
| **Write tests** | tests following the project's existing test conventions |
| **Refactor** | a simpler version without changing the behaviour, with the changes explained |
| **Document** | a docstring / doc comment in the language's usual style |
| **Ask Claude…** | opens the prompt box (below) — **Ctrl+Shift+A** |
| **Mention Selection in Claude Code** | only adds the code as context to Claude Code's prompt; you write the question there |

The presets (the first five) are sent at once. They are your own to change: see
[Your own presets](#your-own-presets).

The same actions are in the command palette: **Claude: Ask Claude…**, **Claude: Run
Prompt Preset…** (pick a preset from a list) and **Claude: Mention Selection in Claude
Code**.

## The prompt box

**Ask Claude…** (**Ctrl+Shift+A** in the editor) opens a strip at the bottom of the editor
area, like the find panel. The line above the input says what the question is about and
where it goes (*the method `Shape.area` — shapes/geometry.py:12-30 → Claude Code in
terminal 1*); the input is prefilled with *About the method `Shape.area` in
shapes/geometry.py (lines 12-30): * — type your question after it.

| Key | Does |
|---|---|
| **Enter** | send |
| **Escape** | cancel (back to the editor) |
| **↑ / ↓** | earlier prompts sent from the box in this window (↓ past the newest brings back what you were typing) |

The usual text keys (Ctrl+A, Ctrl+C, Ctrl+V, Ctrl+Z, Ctrl+←/→ …) edit the input; the
editor's shortcuts do not fire while you type there.

## What happens when you send

1. The file and the lines become an **at-mention** in Claude Code's prompt (through the
   editor's IDE connection to Claude Code), so Claude reads exactly that code.
2. The prompt is **typed into Claude Code** in the terminal — only while Claude Code is
   idle at its prompt.
3. The **status bar** says how it went, and the terminal comes to the front (with the
   keyboard focus; `claude.focus_terminal: false` keeps the focus in the editor):

| Status bar | Meaning |
|---|---|
| *Sent to Claude Code in terminal 1* | typed in |
| *Queued for Claude Code in terminal 1: it is busy …* | Claude Code is working; the prompt is typed as soon as it is back at its prompt |
| *⚠ Not sent to Claude Code in terminal 1: …* | refused, with the reason (it has ended, the terminal cannot type into it …). From the prompt box, the box stays open with your text |

When the project has **several** Claude Code terminals, the first action asks which one
(newest first) and later ones use the same one while it runs.

Changed files reload in the editor by themselves when Claude Code edits them.

## Your own presets

The presets are the setting `claude.prompt_presets` — a list of `name` (shown in the
menu) and `template` (the prompt). Put your own list into your user settings
(**Preferences: Open User Settings**) or a project's `.untitled/project.json`; it
replaces the built-in list as a whole, so copy the ones you want to keep:

```jsonc
{
  "claude": {
    "prompt_presets": [
      { "name": "Explain this", "template": "Explain what {target} in {path} (lines {lines}) does and how it works." },
      { "name": "Review", "template": "Review {target} in {path} for bugs and edge cases. Do not change any files yet." },
      { "name": "Translate comments", "template": "Translate the comments of {target} in {path} into English." },
    ],
    "ask_template": "About {target} in {path} (lines {lines}): ",
  },
}
```

Placeholders (anything else in braces stays as you typed it):

| Placeholder | Becomes |
|---|---|
| `{target}` | the code in words: *the method \`Shape.area\`*, *the selected code in the function \`report\`*, *the code at line 7* |
| `{symbol}` | the qualified name: `Shape.area` (empty for a line outside any symbol) |
| `{kind}` | `function`, `method`, `class`, `property`, `section` … |
| `{path}` | the file, relative to the project: `shapes/geometry.py` |
| `{lines}` | the lines as in the gutter: `12-30`, or `7` |
| `{language}` | the syntax of the file: `python`, `cpp`, `markdown` … |
| `{selection}` | the selected text; without a selection the symbol's (or the line's) source |

`claude.ask_template` is what the prompt box starts with (same placeholders; empty =
an empty box).

A preset can also get its own key binding, e.g. in your user keymap:

```jsonc
{ "keys": ["ctrl+k", "ctrl+e"], "command": "claude.run_preset", "args": { "name": "Explain this" }, "when": "editor_focus" }
```

The context key `claude_available` (Claude Code runs in a terminal of this project) can
be used in such `when` clauses ([Key bindings](keybindings.md)).

## Settings

| Setting | Default | |
|---|---|---|
| `claude.prompt_presets` | the five above | the presets of the Claude menu |
| `claude.ask_template` | `About {target} in {path} (lines {lines}): ` | the prompt box's starting text |
| `claude.focus_terminal` | `true` | after sending, the keyboard focus goes to the Claude Code terminal |

All settings: [reference](reference/settings.md#claude).
