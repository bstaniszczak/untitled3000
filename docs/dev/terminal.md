# Integrated terminal

User guide: [Terminal and Claude Code](../user/terminal.md). Design: ARCHITECTURE §7 (pinned
workspaces), §9b (the terminal ↔ Claude Code seam), §11 (panes).

```
core/terminal_profiles.py     profiles (parse, default per project, where they run, launch plan) — pure
core/claude_target.py         the seam: make_target, launch_spec, TargetRegistry, PromptSink
services/terminal/pty.py      PtyBackend: ConPTY (pywinpty) + job object / openpty + process group
services/terminal/session.py  TerminalProcess: reader / writer threads, batched output, exit code
services/terminal/prompt.py   IdleTracker (idle at Claude Code's prompt), ModeTracker, paste_payload
services/terminal/keys.py     which keys the terminal keeps (terminal_owns_key, editor_keys)
services/terminal/theme.py    editor theme → xterm.js theme
platform/winjob.py            job object (kill_on_close for terminals)
platform/posixpty.py          openpty / TIOCSWINSZ / TIOCSCTTY
ui/terminal/subsystem.py      the window subsystem (pane, context key, workspace hook, menu, close)
ui/terminal/manager.py        TerminalManager — frame.ext.get("terminal"): terminals, targets, PromptSink
ui/terminal/view.py           TerminalView: the web view, JS bridge, batched writes
ui/terminal/pane.py           TerminalPane: tab strip + view
ui/terminal/commands.py       terminal.* commands
data/terminal/                terminal.html / .js / .css + vendor/xterm (xterm.js 6.0.0, addon-fit 0.11.0)
```

## Processes (`services/terminal/`, no wx)

`spawn_pty(argv, env, cwd, cols, rows)` starts a program on a pseudo-terminal:

- **Windows**: ConPTY through **pywinpty** (`winpty.PTY`, its bundled `conpty.dll` /
  `OpenConsole.exe`). The program is looked up on the profile environment's `PATH`
  (`PATHEXT`); `.cmd` / `.bat` (npm shims) run through `cmd.exe /d /s /c "…"`. Right after
  the spawn the process goes into a **job object with `KILL_ON_JOB_CLOSE`**
  (`platform/winjob.ProcessJob(pid, kill_on_close=True)`): `kill()` terminates the job — the
  whole tree, grandchildren included — and if the editor dies the kernel closes the handle
  and kills the tree too. (A grandchild started in the first instant before the assignment
  can escape — the same caveat as for git / LSP processes.) The environment block is
  `NAME=value\0…\0`; ConPTY hands out decoded text.
- **POSIX**: `os.openpty()` + `subprocess.Popen(start_new_session=True,
  preexec_fn=make_controlling_tty)` (the slave becomes the controlling terminal of the new
  session, so Ctrl+C / job control work); output bytes go through an incremental UTF-8
  decoder; resize = `TIOCSWINSZ` (the kernel sends `SIGWINCH`); kill = `SIGHUP` to the
  process group and to every other process of the session (background jobs have process
  groups of their own; Linux `/proc`, `platform/posixpty.session_members`), `SIGKILL` 0.5 s
  later. Reads poll (`select`, 0.25 s): a background job that keeps the slave open after the
  shell ended (`sleep 60 &`) would otherwise prevent the end of the stream. Checked inside
  WSL (bash: size, resize, Ctrl+C through the line discipline, kill with a background job).

`TerminalProcess` wraps one backend. **Threads, not the asyncio loop**: a PTY read blocks
for the life of the program, so each terminal has a reader thread (spawn + read loop) and a
writer thread (input / resize / never blocks the GUI on a full pipe); the default executor
must not be occupied by long-lived reads. Output is appended to a pending list; one delivery
per burst is posted to the GUI (`Dispatcher.post`); above `HIGH_WATER` (1 M characters)
undelivered the reader waits — the child is throttled instead of memory growing. The last
256 K characters stay in `transcript` (tests, diagnostics). `on_exit(code, error)` comes once,
after the last output (`error` = it could not start).

## Profiles and launches (`core/terminal_profiles.py`)

`terminal.profiles` is an **object keyed by id** (not a list) so user settings merge into the
built-in profiles field by field. `parse_profiles` → `Profile`; `available(profiles,
platform)`; `default_profile_id` (project.json `terminal.default_profile` → the WSL profile
for a WSL project → `terminal.default_profile` → `powershell` / `shell`);
`claude_profile_id` (project.json `terminal.claude_profile` → `terminal.claude_profile` →
`claude`).

`plan_target(profile, …)` decides *where* it runs via `claude_target.make_target` (kind
`windows` / `wsl` / `posix`; for WSL the distribution and Linux cwd **from the project
path**): shells on the host, `wsl` / `claude` kinds inside the project's distribution for a
WSL project, `run_in` / `distro` override. `plan_launch(…)` builds the PTY launch **only**
through `claude_target.launch_spec` — never a hand-built `wsl.exe` line:

| profile | Windows-drive project | WSL project |
|---|---|---|
| PowerShell | `pwsh.exe -NoLogo` (cwd = project) | same, cwd = the UNC folder |
| WSL | `wsl.exe` (cwd = project; WSL's default distro) | `wsl.exe -d <distro> --cd <linux cwd>` (login shell; variables via `WSLENV`) |
| Claude Code | `claude.exe` (+ bridge env in the env block) | `wsl.exe -d <distro> --cd <cwd> --exec [env K=V …] sh -c LOGIN_SCRIPT u3k claude` |
| Compose Shell | `docker.exe compose exec -w /app/… web sh -c …` (cwd = project) | `wsl.exe -d <distro> --cd <linux root> --exec sh -c LOGIN_SCRIPT u3k docker compose exec …` |

**`compose` profiles** (a shell or a command in a docker compose service) need docker's
answer before they can start — which services exist, which one runs, where the current
folder is inside the container. The manager therefore lets a subsystem **resolve** a kind:
`TerminalManager.add_profile_resolver("compose", resolver)` (the Docker support,
[docker.md](docker.md)), `await resolver(profile, root, folder, options)` →
`ComposeLaunch(service, args, program, workdir, mode, title)` on the AsyncRuntime, after the
profile was chosen and before the program is looked up on `PATH` (`launch.program`, i.e.
docker). `compose_command(compose_args, service, command, workdir=…, mode="exec" | "run",
env=…)` builds the arguments: `compose [-f …] exec -w <dir> <service> sh -c 'bash, else
sh'` (`SHELL_FALLBACK`) or `run --rm …`; the profile's `env` goes into the container
(`-e`). `plan_target` starts a compose terminal in the **project folder** (the compose
project) whatever folder it was opened from; `plan_launch(…, compose=launch)` runs
`[docker, *args]` on the host or, for a WSL project, the distribution's `docker` through the
login shell. A compose profile is never the automatic default terminal (only when a
project's `terminal.default_profile` names it). A resolver that raises fails the terminal
with its message. `new_terminal(…, title=…, close_on_exit=…, options=…)`: the tab label,
a per-terminal `close_on_exit` (commands keep their output with `"never"`) and the
resolver's options (service, command, mode).

`terminal_env` drops variables a terminal must not inherit: `U3K_*`, `VSCODE_*`,
`TERM_PROGRAM*`, `CLAUDECODE`, `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_SSE_PORT`,
`ENABLE_IDE_INTEGRATION`, `WEBVIEW2_USER_DATA_FOLDER` (an editor started from VS Code or from
a Claude Code session would otherwise make `claude` believe it runs there), and sets
`TERM=xterm-256color`, `COLORTERM=truecolor`. Looking programs up on `PATH` reads the file
system, so `TerminalManager` does it in the executor.

## The view (`ui/terminal/view.py`, `data/terminal/`)

**One web view per window, one xterm.js instance per terminal** (of every project). The page
is loaded once (`file:` URL, CSP `script-src 'self'`, no eval, no network — like the Markdown
preview) and driven with `RunScriptAsync` only; `AddScriptMessageHandler("wx")` before
`LoadURL`; calls before `ready` are queued. `EnableBrowserAcceleratorKeys(False)` keeps F5,
Ctrl+F, Ctrl+P … away from the browser engine.

JS API (`U3KT.*`, documented at the top of `terminal.js`): `configure`, `setTheme`,
`create(id, {watch, cols, rows})`, `show(id, focus)`, `write({id: [data, seq]})`, `paste`,
`clear`, `copy`, `selectAll`, `report`, `capture`, `dispose`. Page → host messages: `ready`,
`created` (size after the first fit — the PTY is spawned only then, at the right size),
`data` (input), `resize`, `title`, `key`, `copy`, `paste`, `menu`, `focus`, `screen`, `error`.

Output is batched per terminal and flushed at most ~60×/s, ≤ 512 K characters per terminal
per script. xterm.js answers the terminal queries ConPTY / programs send (DA1 `ESC[c`,
DSR …) through `onData`, which goes back to the PTY like typing.

**Keys.** WebView2 runs in its own process: the frame's `EVT_CHAR_HOOK` never sees a key
typed into the page (measured). The page therefore decides: keys the terminal owns
(`services/terminal/keys.terminal_owns_key` — keys without Ctrl / Alt, Escape, Ctrl+letters,
Alt+letters, editing keys) go to xterm.js; the **first keys of all key bindings it does not
own** plus `terminal.editor_keys` (`editor_keys(...)`, sent with `configure`) are posted as
`key` messages and fed to the window's `KeyResolver` (`TerminalManager.page_key`; a pending
chord switches the page to `capture` so the second key comes too). Copy / paste keys are
handled in the page (Ctrl+C copies only with a selection). Key names come from `event.code`
(layout independent) with a `keyCode` fallback; AltGr characters are text. On Linux / macOS
the frame's hook sees the keys first, so the web view carries `owns_key =
terminal_owns_key` (the REPL pane's pattern) and the page does not forward
(`forwardKeys` false) — not verified on those platforms yet.

## The manager (`ui/terminal/manager.py`)

`frame.ext.get("terminal")` → `TerminalManager`. A `Terminal` goes `resolving` (profile,
project.json, `PATH` lookup in the executor) → `waiting` (for the page's size and the launch
hooks) → `running` → `exited` / `failed`.

- **Pane**: `PaneSpec("terminal", "Terminal", "bottom", (700, 260), visible=False)`; the tab
  strip shows the current project's terminals; `on_shown` refreshes and (setting
  `terminal.start_on_show`) starts the default profile in a project without a terminal,
  0.2 s later (never during the first paint). Nothing heavy is imported at startup: the web
  view, xterm.js, `wx.html2`, pywinpty and the session code load with the first terminal.
- **Pinned alive** (ARCHITECTURE §7): `WorkspaceHook(keep_alive=has_live_process,
  close_warnings=running_claude, shown=…, discarded=…)`. Parking a project hides its tabs;
  its xterm.js instances keep receiving output (no replay buffer needed; a TUI repaints on
  the next resize). `discarded` closes ended terminals of a freed workspace. `on_close` kills
  every tree. `project_badge(root)` marks projects in the switcher (`project.switch`).
- **Claude Code targets**: the window's `TargetRegistry` is `frame.ext.get("claude_targets")`
  (provided by whichever subsystem installs first). For a Claude Code terminal the manager
  adds `ClaudeTarget` (from `plan_target`) **before** the spawn, then runs every **launch
  hook** — `add_launch_hook(hook)`, `hook(target, proceed)`: the IDE bridge starts its server,
  completes the target (`registry.update(target.with_bridge(…))`) and calls `proceed()`; the
  spawn waits for all hooks, at most `terminal.claude.bridge_timeout_s`. The launch then uses
  the registry's current target (`launch_spec` merges `bridge_env`). After the spawn
  `with_pid(pid)`; when the process ends the target is removed.
- Other helpers for the bridge / actions: `claude_targets(root)`, `start_claude(root)`,
  `terminal_for_target(target)`, `reveal(terminal_id, focus=…)`.

## PromptSink (`send_when_idle`)

`TerminalManager.send_when_idle(target, text, queue=True) -> SendResult`:

- `sent` — Claude Code is idle at its prompt: `text` is written as **one bracketed paste**
  (`ESC[200~ … ESC[201~` when the program enabled mode 2004 — `ModeTracker` follows its
  output), escape characters stripped (the text cannot end the paste or inject sequences),
  line breaks as `\r`; a **trailing line break submits**: Enter is written
  `terminal.claude.submit_delay_ms` after the paste;
- `queued` — busy (the reason says why); queued prompts are typed one at a time whenever the
  heuristic says idle again (checked on every screen report and every 0.25 s);
- `refused` — no such terminal, not Claude Code, the process ended, or busy with
  `queue=False`.

**The idle heuristic** (`services/terminal/prompt.IdleTracker`). Claude Code is an Ink TUI: it
hides the real cursor and draws its own, so the cursor position says nothing. Idle means:
(1) no output for `terminal.claude.quiet_ms` (the spinner redraws several times a second
while it works); (2) a **screen report** newer than the last output (the page sends the
visible lines `quiet_ms` after the output settles — only for Claude Code terminals — or on
request) with no line matching `terminal.claude.busy_pattern` (`esc to interrupt`), a line
matching `terminal.claude.prompt_pattern` (`>` / `❯`, optionally in a `│` box) among the
last 12 non-empty rows, and **nothing typed after it** — the report's `solid` lines blank
every dim or grey cell (bright black, the 256-colour greys, low-saturation RGB greys), so the
grey placeholder `Try "…"` counts as empty; (3) no keystroke in the terminal for `quiet_ms`.
A selection menu (`❯ No, exit`) reads as "the prompt already contains text" → not idle.
Checked against Claude Code 2.1.x; the patterns are settings so a UI change needs no code.

## Tests

- `tests/services/terminal/test_terminal_pty.py` — real processes: output + exit code, `cmd
  /c echo`, missing program, cwd + Unicode, write + resize (child reports its size), kill
  tree (a grandchild's heartbeat file stops), back-pressure, transcript bound, command lines.
- `tests/services/terminal/test_terminal_prompt.py` — the idle heuristic, mode tracking,
  paste payload, key policy, theme.
- `tests/core/test_terminal_profiles.py` — parsing, default / Claude profile per project,
  launches (WSL login shell, Claude Code in WSL with `env K=V` / `WSLENV`, `run_in`, posix).
- `tests/ui/test_terminal.py` — real window + web view: the lazy pane, a Python one-liner whose
  output is read back from xterm.js (`report` → `screen`), several terminals and kill,
  exit / `close_on_exit`, missing program, profile picker, park / resume with keep_warm 0
  (process alive, output while parked), close warning for Claude Code, launch hooks + bridge
  env, PromptSink with a fake PTY (queue, busy screen, bracketed paste + Enter, exit).
