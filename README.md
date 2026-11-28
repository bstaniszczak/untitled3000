<p align="center">
  <img src="src/untitled3000/data/images/logo.png" alt="Untitled 3000" width="480">
</p>

# Untitled 3000

A fast, keyboard-driven code editor for Windows, Linux and macOS, written in Python with
wxPython and the Scintilla editing component. Everything it does is a named command you can
find in the command palette and bind to a key; settings and key bindings are plain JSONC
files that apply the moment you save them.

![The editor window: the file tree and the Outline pane on the left, a Python file with git change bars, the minimap on the right](docs/user/images/editor-overview.png)

## Features

- **Editing**: multiple selections and carets (add the next occurrence, select all
  occurrences, skip one, undo a selection step), column selection, line tools, find /
  replace with regular expressions, Find in Files, hot exit (unsaved tabs survive a restart),
  minimap.
- **Navigation**: Goto Anything (files, `:line`, `@symbol`), the command palette, a project
  switcher; several projects open at once; projects inside **WSL** (`\\wsl.localhost\…`).
- **Code intelligence** over the Language Server Protocol: diagnostics, completion, hover,
  go to definition, references, rename, formatting, code actions — set up out of the box for
  **Python** (basedpyright + ruff) and **C / C++** (clangd).
- **Git**: change bars, inline blame, a Changes pane (stage / unstage / discard per file, hunk
  or line), commit and amend, branches, fetch / pull / push, merge conflicts.
- **Code review**: GitHub pull requests and GitLab merge requests (through `gh` / `glab`):
  diffs, review comments in the editor, replies, suggestions, submitting reviews.
- **Debugger**: Python (debugpy) and C / C++ (lldb-dap) with breakpoints, conditions and
  logpoints, stepping, variables, watches and a debug console.
- **MicroPython**: connect a board over USB, a REPL, run the current file on the board, sync,
  edit files on the device, tracebacks mapped back to your project.
- **Markdown preview** next to the text or in a tab, including Mermaid diagrams.
- **Plugins** installed from git repositories, on a small, documented API.
- **Settings import** from other editors: preferences, key bindings and colour schemes, with
  a preview of every change ([details](docs/user/importing-settings.md)).
- **Installers with batteries included**: Python, ruff, basedpyright, ripgrep (and git on
  Windows) come with the editor, so Python work needs nothing else installed.

## Status

Early and pre-1.0 (**0.1.0**): expect rough edges, and settings, commands and the plugin API
may still change between minor versions. See the
[changelog](CHANGELOG.md).

## Installing

Download the package for your system from
[GitHub Releases](https://github.com/mstaniszczak/untitled3000/releases):

- **Windows 10 / 11**: `…-win-x64-setup.exe` (installs for your user, no administrator rights)
  or the portable `…-win-x64-portable.zip`. The installer is not signed; if SmartScreen warns,
  choose *More info → Run anyway*.
- **Linux** (x86-64, glibc 2.35 or newer, GTK 3 / WebKitGTK 4.1): `Untitled3000-x86_64.AppImage`
  — make it executable and run it.
- **macOS 11 or newer** (Apple silicon): `…-macos-arm64.dmg`. The app is not signed: start it
  the first time with right-click (Control-click) → **Open** → **Open**.

Details, updating and uninstalling: [Installing and updating](docs/user/install.md).

## Running from source

You need [uv](https://docs.astral.sh/uv/) (it fetches Python 3.12 if you do not have it).

```
uv sync
uv run untitled3000            # or: uv run untitled3000 path/to/folder-or-file
uv run pytest                  # the test suite
```

On Linux, wxPython is built from source the first time (it needs the GTK / WebKitGTK
development packages — see the [developer guide](docs/dev/README.md)).

## Documentation

All documentation is in [docs/](docs/README.md): the user guide, the generated reference of
commands, key bindings and settings, and the developer guide. Inside the editor, the
**Help** menu opens the same pages.

## Reporting bugs

Please open an issue on [GitHub Issues](https://github.com/mstaniszczak/untitled3000/issues).
Include what you did, what you expected and what happened, and paste the version details
from **Help → About Untitled 3000 → Copy Version Info**. The log file helps too (where it is:
[Installing and updating](docs/user/install.md)).

## Licence

[MIT](LICENSE). The third-party components and their licences are listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
