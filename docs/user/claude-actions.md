# Claude actions: ask Claude Code about the code at the caret

Claude Code runs in the editor's integrated terminal (the real `claude` command line
tool, logged in with your own account — the editor stores no tokens). The **Claude
actions** send it a question about the code you are looking at, without copying names
and line numbers by hand: right-click a function, pick *Claude ▸ Explain this*, and the
question is sent to Claude Code together with the file and the lines it is about.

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

Without Claude Code installed, the submenu and these commands are hidden (setting
`claude.enabled`; see
[Without Claude Code installed](claude-code.md#without-claude-code-installed)).

## The prompt box

**Ask Claude…** (**Ctrl+Shift+A** in the editor) opens a strip at the bottom of the editor
area, like the find panel. The line above the input says what the question is about and
where it goes (*the method `Shape.area` — shapes/geometry.py:12-30 → Claude Code in
terminal 1*); the input is prefilled with *About the method `Shape.area` in
shapes/geometry.py (lines 12-30): * — type your question after it.

| Key | Does |
|---|---|
| **Enter** | send (submitted in Claude Code at once) |
| **Escape** | cancel (back to the editor) |
| **↑ / ↓** | earlier prompts sent from the box in this window (↓ past the newest brings back what you were typing) |

The usual text keys (Ctrl+A, Ctrl+C, Ctrl+V, Ctrl+Z, Ctrl+←/→ …) edit the input; the
editor's shortcuts do not fire while you type there.

## What happens when you send

**One action is one prompt, and it is submitted** — you never have to go to the terminal
and press Enter:

1. The prompt starts with Claude Code's own **file reference**, exactly what Claude Code
   types itself for an at-mention — `@shapes/geometry.py#L12-30 Explain what the method
   …` — so Claude reads exactly those lines (`claude.reference: false` leaves it out).
2. It is **pasted into Claude Code** in the terminal (one paste, also when it has several
   lines) and then **Enter** is pressed as a separate key once Claude Code has taken the
   paste. With `claude.auto_submit: false` it is only pasted, for you to edit and send.
3. The **status bar** says how it went, and the terminal comes to the front (with the
   keyboard focus; `claude.focus_terminal: false` keeps the focus in the editor):

| Status bar | Meaning |
|---|---|
| *Sent to Claude Code in terminal t1* | pasted and submitted |
| *Pasted into Claude Code in terminal t1 — edit it there and press Enter* | `claude.auto_submit` is off |
| *Waiting for Claude Code in terminal t1: it is busy …* | Claude Code is working (its spinner runs); the prompt is sent as soon as it is back at an empty prompt |
| *⚠ Not sent to Claude Code in terminal t1: …* | refused, with the reason: a question or dialog is open in its terminal (folder trust, a permission question …), it says *Not logged in*, you are typing there, it has ended … From the prompt box, the box stays open with your text |

**A prompt that waits** — only while Claude Code is busy — is shown on the right of the
status bar: *1 prompt waiting for Claude Code — click to cancel* (or **Claude: Cancel
Waiting Prompt**). There is never more than one per terminal: a newer action replaces it.
It expires after `terminal.claude.queue_timeout_s` (5 minutes) with a message, and it is
dropped — not mixed in — when text appears in Claude Code's input meanwhile.

**Text in Claude Code's input** (you typed something there) is **replaced** by the
prompt, without asking: the editor clears it with Escape, Escape, waits until Claude Code
shows the empty input, then pastes the prompt and presses Enter. If the input could not be
cleared (or Claude Code showed a dialog instead), nothing is pasted and the status bar
says so. With `claude.confirm_replace_input: true` you are asked first — **Replace it**,
**Append to it** (your text and the prompt are sent together) or **Cancel**. A prompt that
waits for a busy Claude Code replaces only the text that was there when you sent it; text
you type while it waits is kept (the prompt is dropped with a message).

**The file chip is not text.** While the editor is connected, Claude Code shows the file
or selection you are in at the start of its input — `[⧉ In views.py]`,
`[⧉ 3 lines selected]`. That is context Claude Code adds by itself; the input still counts
as empty (no Escape keys: on an empty input Escape, Escape would open Claude Code's
*Rewind* dialog). Should a Claude Code update draw the chip differently, adjust
`terminal.claude.context_chip_pattern`.

**Several Claude Code terminals in one project**: the actions — and the selection and
at-mentions — go to the **active** one: the Claude Code terminal you focused or used last.
The first action asks which one (the active one first); after that the status bar shows
*→ Claude Code in t2* — click it (or **Claude: Choose Claude Code Terminal…**) to pick
another. Clicking into another Claude Code terminal makes that one active.

**Mention Selection** only adds the reference to Claude Code's input (it sends no
question, so there is nothing to submit) — type your question there and press Enter.

Changed files reload in the editor by themselves when Claude Code edits them.

## Your own presets

The presets are the setting `claude.prompt_presets` — a list of `name` (shown in the
menu) and `template` (the prompt). Put your own list into your user settings
(**Preferences: Open User Settings**) or into the `"settings"` object of a project's
`.untitled/project.json` (`"settings": {"claude": {"prompt_presets": [...]}}`); it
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
| `claude.auto_submit` | `true` | submit the prompt (paste + Enter); `false` = only paste it |
| `claude.reference` | `true` | start the prompt with `@path#L12-30` |
| `claude.confirm_replace_input` | `false` | text in Claude Code's input: `false` = replace it without asking; `true` = ask Replace / Append / Cancel |
| `claude.broadcast_selection` | `false` | with several Claude Code terminals, send the selection to all of them |
| `terminal.claude.queue_timeout_s` | `300` | how long a prompt waits for a busy Claude Code |
| `terminal.claude.context_chip_pattern` | `\[\u29c9[^\]]*\]` | Claude Code's file / selection chip in its input (`[⧉ In views.py]`), not counted as text |

All settings: [reference](reference/settings.md#claude).
