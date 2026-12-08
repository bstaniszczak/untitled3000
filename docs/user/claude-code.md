# Claude Code

Untitled 3000 works with [Claude Code](https://docs.anthropic.com/en/docs/claude-code) the
way VS Code and the JetBrains IDEs do: Claude Code, running in the editor's terminal, is
connected to the editor. It sees which file you are in and what you selected, it reads your
problems (diagnostics), and when it asks for permission to change a file it shows the
change in a **diff tab** — you accept or reject it there. File paths it prints in the
terminal (`feeds/views.py:15`) open in the editor with **Ctrl+click**.

The editor does not run Claude itself and does not talk to Anthropic: it hosts the real
`claude` program, which keeps its own login and subscription. Everything between the editor
and Claude Code stays on your computer (see [Privacy](#privacy)).

Everything is in the **Claude** menu and the command palette (`Claude: …`). Asking Claude about the code at the caret (the right-click
*Claude* submenu, prompt presets, the prompt box) is described in
[Claude actions](claude-actions.md).

## Starting Claude Code

Open a **Claude Code terminal** in the project (the integrated terminal's Claude Code
profile). The editor starts the project's *bridge* — a small local server that Claude Code
connects to — before `claude` starts, and tells it where to connect, so it is connected
right away; you don't need `/ide`.

- All Claude Code terminals of a project share its bridge; each one has its own connection
  point (port and lock file), so the editor knows which Claude Code is which. A project
  inside WSL (`\\wsl.localhost\<distro>\…`) runs the distribution's own `claude`; it gets
  Linux paths from the editor (see [WSL](#projects-inside-wsl)).
- The bridge stops when the project's last Claude Code terminal closes.
- A `claude` you started yourself in another terminal can connect too, while the project's
  bridge is running: type `/ide` in it and pick *Untitled 3000* (one entry per Claude Code
  terminal of the project).

### Several Claude Code terminals

With two or more Claude Code terminals in a project, your selection and the at-mentions go
to the **active** one only — the Claude Code terminal you clicked into (or that a Claude
action used) last; the status bar shows it as *→ Claude Code in t2* (click: choose
another). `claude.broadcast_selection: true` sends the selection to all of them.

### Another Claude Code login or configuration (`CLAUDE_CONFIG_DIR`)

Claude Code keeps its login and settings in `~/.claude` — or in the folder the variable
`CLAUDE_CONFIG_DIR` names (e.g. an alias `claude-cp='CLAUDE_CONFIG_DIR=~/.claude-cp
claude'`). The editor's Claude Code terminals get it from, first match wins:

1. the profile's own `env` — e.g. a second profile in your user settings:

   ```jsonc
   "terminal": {"profiles": {"claude_cp": {
     "name": "Claude Code (cp)", "kind": "claude", "command": ["claude"],
     "env": {"CLAUDE_CONFIG_DIR": "~/.claude-cp"}
   }}}
   ```

   (*Terminal: New Terminal… ▸ Claude Code (cp)*; `"terminal": {"claude_profile":
   "claude_cp"}` in a project's `.untitled/project.json` makes it that project's Claude
   Code);
2. the project: `.untitled/project.json` → `{"claude": {"config_dir": "~/.claude-cp"}}`;
3. the setting `claude.config_dir` (empty = Claude Code's default).

`~` is the home folder **where claude runs**: your Windows profile folder for a Windows
project, the Linux home inside the distribution for a project inside WSL. Claude Code
finds the editor either way: it also looks into `~/.claude/ide` when `CLAUDE_CONFIG_DIR`
is set, which is where the editor announces itself.

**Which folder (and login) a terminal uses**: hover over its tab — *Claude Code · config:
~/.claude-cp*, *config: default (~/.claude)* when nothing is set, *(inherited)* when it
comes from the editor's own environment. **Claude: Show Bridge Status** lists the same
line for every Claude Code terminal. In Claude Code itself, `/status` shows the account
and the login method, and `!echo $CLAUDE_CONFIG_DIR` the folder it was started with
(empty = `~/.claude`).

## Without Claude Code installed

You don't need Claude Code to use the editor. When it is not installed, the editor hides
what only works with it: the **Claude** menu of the menu bar, the *Claude* submenu of the
editor's right-click menu, the
`Claude: …` commands in the command palette, the Claude Code profile in the terminal's
profile lists (*New Terminal…*, the pane's **+** menu) and *Terminal: New Claude Code*, and
the Claude fields of the status bar. **Claude: Check Installation** stays in the command
palette and always works.

The setting `claude.enabled` decides:

| Value | The Claude integration is shown … |
|---|---|
| `"auto"` (default) | when Claude Code is installed where the project's Claude Code terminal would start it |
| `true` | always — e.g. `claude` runs through `npx`, a wrapper script or a path the check does not see |
| `false` | never |

With `"auto"`, a Claude Code terminal that is running in the project shows the integration
whatever the check says; `false` hides it even then.

With `"auto"` the editor looks for the command of the project's Claude Code profile
(`terminal.claude_profile`, its `command`; normally `claude`) **in the background** — it
never delays startup or typing — exactly where *Terminal: New Claude Code* would start it:

- on Windows, Linux and macOS: on `PATH`, the way the terminal finds programs (on Windows
  also npm's `claude.cmd`);
- for a project **inside WSL** (or a Claude Code profile with `"run_in": "wsl"`): inside
  that distribution, through your login shell (`command -v claude` — so an npm / nvm /
  native install set up in `~/.profile` or `~/.bashrc` counts). Claude Code itself is
  never run. This happens only when such a project is opened — a WSL project you are not
  working on never starts WSL — and the answer is kept per distribution until you check
  again.

Until the check has answered (or when it could not answer, e.g. WSL did not respond), the
integration stays shown. The editor checks again when `claude.enabled`,
`terminal.claude_profile` or `terminal.profiles` change and when you switch projects.

**Claude: Check Installation** (also in the **Claude** menu) checks right away and says in
the status bar where Claude Code was found — `Claude Code found: C:\Users\me\.local\bin\claude.exe`,
`Claude Code found in Ubuntu: /home/me/.local/bin/claude` — or that it is missing and how
to install it. Use it after installing Claude Code while the editor is open.

## The status bar

Right end of the status bar, for the project shown in the window:

| Text | Meaning |
|---|---|
| `Claude: waiting` | the bridge runs; Claude Code has not connected yet (it is starting) |
| `Claude: connected` | Claude Code is connected (`Claude: 2 connected` with two sessions) |
| `Claude: blocked` | WSL (NAT): the Windows firewall drops Claude Code's connection — see [Projects inside WSL](#projects-inside-wsl) |
| `Claude: unreachable` | Claude Code cannot reach the editor (a WSL distribution without networking …) |

Click it for **Bridge Status…** (where the bridge listens, its lock file, which
configuration folder each Claude Code terminal uses, who is connected), **Restart
Bridge** and **Close All Diff Tabs**.

## What Claude Code sees

- **Your selection.** When you select text (or move the caret), Claude Code is told which
  lines of which file (its prompt area shows that lines are selected). Nothing is
  sent to Anthropic until you send a prompt; Claude uses the selection when you ask about
  "this".
- **Claude: Mention Selection in Claude Code** puts the selected lines into Claude Code's
  prompt as a reference (`@src/app.py#L10-20`), ready for your question
  ([Claude actions](claude-actions.md)).
- When it asks: the open tabs, the project folder, whether a file has unsaved changes, and
  the **problems** the language servers found (the Problems pane's list).

## What Claude Code can do in the editor

- **Propose a change** — in a diff tab (below).
- **Read the problems** the language servers found ("what problems does the IDE report?").

**What it cannot do: open a file in the editor.** Claude Code 2.1.x gives its model only
two of the editor's tools — the problems (`getDiagnostics`) and running code in a
notebook; opening files, the list of tabs and saving are not offered to it at all (also
in VS Code). So when you ask *"open views.py at line 15"*, Claude Code cannot do it through
the editor; it may answer that it cannot, or try a program it knows (such as VS Code's
`code -g`). Instead:

- **Ctrl+click** a path it printed — `feeds/views.py:15`, `src/app.py:12:5`,
  `File "…", line 42` — and the file opens in the editor at that line (see
  [Terminal](terminal.md#file-links));
- or Goto Anything (**Ctrl+P**) with `views.py:15`.

## Diff tabs: accept or reject

When Claude Code **asks for permission** to edit or create a file, the editor opens a tab
named like `✻ [Claude Code] app.py (1a2b3c) ⧉`, and Claude Code's terminal shows *Opened
changes in Untitled 3000 ⧉*. This needs Claude Code's **Diff tool** set to `auto` (its
default; `/config` → *Diff tool*). Claude Code shows no diff — neither here nor in its
terminal — when it does not ask: edits allowed automatically are written at once. Claude
Code 2.1.x **starts in *auto* mode** (*⏵⏵ auto mode on* under its input), where it decides
itself which edits need no question; *accept edits* mode and allow rules in its settings
skip the question too. To review every edit as a diff, switch to the default mode with
**Shift+Tab** in Claude Code (until the mode line no longer says *auto* / *accept edits*). Answering the question in the terminal instead works too; the diff tab then closes.

- a bar on top: *Claude Code proposes to change app.py*, the path, how many lines are added
  and removed, **Accept** and **Reject**;
- below it the change as a unified diff (`-` old lines, `+` new lines), read-only.

Claude Code waits for your decision (the terminal shows it is waiting):

- **Accept** (the button, or **Claude: Accept Proposed Changes**) — Claude Code writes
  the file. A tab of that file without unsaved changes reloads by itself. If the tab has
  unsaved changes, the editor asks which version to keep (the usual "changed on disk"
  bar); the diff tab warns you about this before you accept.
- **Reject** (the button, **Claude: Reject Proposed Changes**, or just closing the tab) —
  the file stays as it is; Claude Code is told you rejected the change and usually asks
  what to do instead.

If Claude Code stops (or the terminal closes) while a diff is open, its tab closes.
**Close All Diff Tabs** closes every diff tab of the window (open proposals count as
rejected).

## Reviewing what Claude Code changed

The editor takes a checkpoint before every prompt it sends to Claude Code and lists the
files changed since then in the **Agent changes** tab of the Claude Code terminal (next
to its *Console*, at the bottom of the Terminal pane; *Claude ▸ Agent Changes*): a diff
per file, accept or revert a file, all files or one hunk. See
[Agent changes](agent-changes.md).

## Projects inside WSL

For a project in a WSL distribution the editor runs on Windows and Claude Code inside the
distribution, so they talk across the WSL network boundary:

- with WSL's *mirrored* networking (`networkingMode=mirrored` in `.wslconfig`) the bridge
  listens on `127.0.0.1` as usual;
- with the default *NAT* networking it listens only on the Windows side of the WSL virtual
  network (the address the distribution reaches Windows at — never on all network
  interfaces). The first time, Windows Firewall asks whether Untitled 3000 may accept
  connections: click **Allow** and tick *public* networks too (Windows does not say which
  profile the WSL network has). Right after starting the bridge the editor checks from
  inside the distribution that Claude Code can reach it; if the firewall drops the
  connection the status bar says `Claude: blocked` and **Bridge Status…** explains the
  fix: allow the editor in the firewall (or an inbound rule for its program), or switch WSL
  to mirrored networking — then **Claude: Restart Bridge**. The editor never changes the
  firewall or `.wslconfig` itself.

Paths are translated both ways (`\\wsl.localhost\Ubuntu\home\me\p\a.py` ↔
`/home/me/p/a.py`), and the lock file goes into the distribution's `~/.claude/ide` (marked as coming from
Windows, so the distribution's Claude Code accepts it). Claude Code is told the address to
connect to when the editor starts it.

## Privacy

- The bridge listens on your computer only (`127.0.0.1`, or the WSL virtual network
  adapter for WSL projects), on a random port.
- Every session gets a new random **token**; Claude Code must present it, other programs
  are refused. The token is in the lock file `~/.claude/ide/<port>.lock` (readable only by
  you), never in the environment or the logs. The lock file is removed when the bridge
  stops; one left behind by a crash is cleaned up the next time a bridge starts.
- The editor sends Claude Code only what is listed above; what Claude Code sends to
  Anthropic is decided by Claude Code and you (your prompts).

## Troubleshooting

- **Claude Code says the IDE is disconnected** — **Claude: Restart Bridge** (same port
  and token; Claude Code reconnects), or `/ide` in Claude Code.
- **Bridge Status…** shows where the bridge listens, its lock file, each terminal's
  configuration folder and the connected Claude Code version.
- **WSL: `Claude: unreachable`** — the reason is in Bridge Status… (e.g. the distribution
  has no network). Mirrored networking avoids most WSL problems.
- **WSL: `Claude: blocked`** — the Windows firewall; see [Projects inside WSL](#projects-inside-wsl).
- **Files or diffs open in VS Code** — Claude Code itself never opens VS Code for a
  terminal connected to Untitled 3000: either its model ran `code …` as a command (it
  cannot open files in the editor, see [above](#what-claude-code-can-do-in-the-editor) —
  tell it to print the path instead, then Ctrl+click it), or something in your Claude Code
  configuration does it (a hook in `~/.claude/settings.json`, `/config` → *Diff tool*).
  The editor does not pass VS Code's or another IDE's terminal variables (`TERM_PROGRAM`,
  `VSCODE_*` …) or those of a Claude Code session it was started from to its terminals,
  so Claude Code does not think it runs inside VS Code.
- **No diff tab for an edit** — Claude Code did not ask for permission (its mode is *accept
  edits* / *auto*, or the edit was allowed by a rule), or its *Diff tool* is `terminal`.
