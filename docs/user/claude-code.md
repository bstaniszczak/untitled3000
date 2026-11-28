# Claude Code

Untitled 3000 works with [Claude Code](https://docs.anthropic.com/en/docs/claude-code) the
way VS Code and the JetBrains IDEs do: Claude Code, running in the editor's terminal, is
connected to the editor. It sees which file you are in and what you selected, it can open
files and read your problems (diagnostics), and when it wants to change a file it shows the
change in a **diff tab** first — you accept or reject it there.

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

- All Claude Code terminals of a project share its bridge. A project inside WSL
  (`\\wsl.localhost\<distro>\…`) runs the distribution's own `claude`; it gets Linux paths
  from the editor (see [WSL](#projects-inside-wsl)).
- The bridge stops when the project's last Claude Code terminal closes.
- A `claude` you started yourself in another terminal can connect too, while the project's
  bridge is running: type `/ide` in it and pick *Untitled 3000*.

## The status bar

Right end of the status bar, for the project shown in the window:

| Text | Meaning |
|---|---|
| `Claude: waiting` | the bridge runs; Claude Code has not connected yet (it is starting) |
| `Claude: connected` | Claude Code is connected (`Claude: 2 connected` with two sessions) |
| `Claude: blocked` | WSL (NAT): the Windows firewall drops Claude Code's connection — see [Projects inside WSL](#projects-inside-wsl) |
| `Claude: unreachable` | Claude Code cannot reach the editor (a WSL distribution without networking …) |

Click it for **Bridge Status…** (where the bridge listens, its lock file, who is
connected), **Restart Bridge** and **Close All Diff Tabs**.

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

- **Open a file** — at a line, a range or a piece of text. The tab comes to the front, the
  keyboard focus stays in the terminal.
- **Save a file** you have open (when it asks for it, e.g. before running tests).
- **Propose a change** — in a diff tab (below).

## Diff tabs: accept or reject

When Claude Code wants to edit or create a file (and you have not allowed its edits
automatically in Claude Code), the editor opens a tab named like
`✻ [Claude Code] app.py (1a2b3c) ⧉`:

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
- **Bridge Status…** shows where the bridge listens, its lock file and the connected
  Claude Code version.
- **WSL: `Claude: unreachable`** — the reason is in Bridge Status… (e.g. the distribution
  has no network). Mirrored networking avoids most WSL problems.
- **WSL: `Claude: blocked`** — the Windows firewall; see [Projects inside WSL](#projects-inside-wsl).
