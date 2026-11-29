# Documentation screenshots

The images in the user guide (`docs/user/images/*.png`) are made by a script, never by hand,
so they can be regenerated whenever the UI changes:

```
uv run python tools/gen_screenshots.py                 # every shot
uv run python tools/gen_screenshots.py git-diff about  # only these
uv run python tools/gen_screenshots.py --list          # the shots and what they need
```

Run it **by hand** on Windows, in a desktop session — it opens the editor's window (and a
dialog, popups and menus) for a few minutes; leave the mouse and keyboard alone
meanwhile. It is not part of the test suite and never runs in CI. Each shot prints one line
(`ok` with the size, `skip` with the reason, or `FAIL`); the exit code is 1 when a shot
failed. Commit the changed PNGs together with the change that made them necessary.

## What it needs

| Needed for | What |
|---|---|
| everything | Windows 10 / 11 at **100 % display scaling** for the committed images (other scales work — images are in physical pixels and the scale is printed) |
| git shots (`git-changes`, `git-diff`) | `git` on `PATH` |
| Markdown preview shots | the WebView2 runtime (always there on Windows 11) |
| `problems-pane` | the Python language servers: `uv sync` installs basedpyright and ruff into `.venv`, which `uv run` puts on `PATH` |
| menu shots (`tab-menu`, `file-tree-menu`, `tutorial-claude-menu`) | Windows (native `#32768` menu windows) |
| tutorial shots that need Django (`tutorial-completion`, `-hover`, `-debug`, `-terminal`) | `uv` on `PATH` and the network (or uv's cache): the tool makes the tutorial project's `.venv` from its `requirements.txt` |
| `tutorial-terminal` | Windows (PowerShell) |

A shot whose requirement is missing is skipped; its old image stays.

## How it works

- **One editor per sample project and theme.** A shot names its project
  (`project=`: `shapes`, the default, or `bookshelf`, the tutorial's) and may name a theme
  (`theme="light"`). The tool groups the chosen shots by both; the first group runs in its
  own process, each other group in a further run of the tool (`--theme …` and the group's
  shot names), so every editor starts with its project and theme (a live switch re-themes
  the native controls too, but a fresh start is the look a user gets).
- **The work folder** (`work_folder()`): on Windows `%PUBLIC%\Documents\u3k-screenshots`
  — paths inside it appear in some images (Find in Files, the Claude diff bar, the Problems
  pane), and unlike the temporary folder it names no user. It is emptied at the start of a
  run and deleted at the end (what WebView2 still holds is removed by the next run).
  Elsewhere: a temporary folder.
- **The tutorial project** (`docs/tutorial/bookshelf`, a small Django app) is made with the
  same function as *Help: Create Tutorial Project…* (`services/tutorial.py`: the files and
  their git history), then gets a `.venv` from its `requirements.txt` (`uv venv` +
  `uv pip install`; without uv the shots that need Django are skipped). The tutorial shots
  (`tutorial-*`, in the order of `docs/user/tutorial.md`) replay the tutorial's steps: the
  edits a reader makes (Ctrl+D, the ruff fix, the rename, the commit) are applied on disk by
  idempotent helpers (`_step_net`, `_step_ruff_fix`, `_step_rename`, `_commit`), so a single
  shot made on its own shows the same state. The Docker shot uses the fake docker
  (`tests/fake_docker.py`, fixed `compose ps` / log output — no engine), the Claude Code
  shots a fake Claude Code client (`tests/fake_claude.py`, connected to the editor's real
  bridge — no `claude`, no model); the debugger and the terminal run for real (pytest under
  debugpy, PowerShell with a short prompt set in `SETTINGS`).

- **Sample project**: `docs/sample/` (a tiny Python package, tests and a README with a
  table, code and a Mermaid diagram) is copied to a temporary folder named `shapes`. With git
  the script gives it a history — `COMMITS` in the script, fixed author and dates, isolated
  git config (`GIT_CONFIG_GLOBAL` = an empty file, set for the whole process, so the editor's
  own git calls use it too) — and then changes the working tree (`UNSTAGED_EDITS`,
  `STAGED_EDITS`, `UNTRACKED`), so the gutter, the file tree colours and the Changes pane
  always show the same modified / staged / untracked files. `docs/sample/` itself is the
  committed state; keep it small and neutral.
- **The editor** starts in the script's process, like the GUI tests: a temporary
  `U3K_HOME` (the real configuration is never read or written) with the settings in
  `SETTINGS` — the default dark theme (`--theme light` for the light one, `--out DIR` to
  write the images elsewhere than the docs), Consolas 11, no caret blinking, no inline blame (it
  shows relative times), no hover popups, no update / plugin checks, no `gh` / `glab` — and
  a client area of `CLIENT_DIP` logical pixels on the primary monitor. The caret of the
  active tab is drawn as if the editor had the focus (`SetSTCFocus`), because the window
  may not be in the foreground.
- **States** are reached through named commands (`frame.run_command(...)`, the same as the
  palette) and the editor's own objects; the script waits for asynchronous work: the file
  tree, git status and gutter, the outline, the language servers (`running`, then the
  diagnostics), the Markdown preview (`rendered`, then until no Mermaid block is left to
  draw — asked through `RunScriptAsync`).
- **Capture** (`untitled3000/platform`, ctypes in `platform/wincapture.py`):
  - `platform.print_window` — `PrintWindow(hwnd, hdc, PW_CLIENTONLY | PW_RENDERFULLCONTENT)`
    into a `wx.MemoryDC` of a 32-bit `wx.Bitmap`: the window draws itself, so other windows
    on top don't matter. (A first try with a 24-bit bitmap and the deprecated `GetHDC()`
    came out black; a blit from a `wx.ClientDC` or `wx.ScreenDC` gives blank / grey areas
    wherever the window is covered.) `PrintWindow` leaves the
    alpha byte at 0 — the script drops the alpha channel. Elsewhere than Windows the script
    falls back to a `wx.ClientDC` blit (the window must be visible on top).
  - **WebView2** (the Markdown preview): `PW_RENDERFULLCONTENT` does include the page here,
    but the script pastes WebView2's own picture over it: `platform.capture_web_view` →
    `ICoreWebView2::CapturePreview` (PNG into an `IStream` on an `HGLOBAL`; vtable slot 30,
    called through ctypes on the pointer `wx.html2.WebView.GetNativeBackend()` returns for
    the Edge backend, after a `QueryInterface` for `IID_ICoreWebView2`). The completion
    handler is a small COM object made of ctypes callbacks; it runs on the GUI thread while
    the event loop is pumped. If the capture is not available the `PrintWindow` result is
    kept and checked for being blank.
  - **Popups**: the command palette / Goto Anything panel is a top-level window of its own —
    captured with `PrintWindow` (with its border) and pasted where it is on screen.
  - **Native context menus** are modal: the script sets a timer, opens the menu (the
    `PopupMenu` of the window is redirected to a fixed position, the mouse is never moved),
    the timer finds the menu window (class `#32768`, this process —
    `platform.popup_menu_windows`), waits for its fade-in, captures it (`PrintWindow`, or the
    screen rectangle — menus are topmost — if that came out blank), pastes it into the window
    capture and closes the menu (`EndMenu`, `platform.close_popup_menu`).
- Each shot crops the composed client area to a widget or region (pane rectangles include
  their caption) and saves a PNG with zlib level 9 (no extra optimiser — no new
  dependency). `is_blank` rejects images of (nearly) one colour.

## Adding a shot

1. Write a function `def my_shot(s: Studio) -> wx.Image` in `tools/gen_screenshots.py`,
   decorated with `@shot("my-shot", "what it shows", *needs)` (`needs`: `git`, `webview`,
   `lsp`, `menus`, `django`; `project="bookshelf"` for the tutorial project,
   `theme="light"` for a shot in the light theme). The name is the file name:
   `docs/user/images/my-shot.png`.
2. Bring the editor into the state with commands (`s.run("view.toggle_git")`), open files
   with `s.open("shapes/geometry.py")`, wait with `wait(lambda: …, "what")` — never with a
   bare sleep where a condition exists. Call `s.ready()` before capturing.
3. Capture with `s.grab()` (and `s.paste_window(img, popup)` / `s.grab_with_menu(open)`),
   crop with `crop(img, rect)`; rectangles from `s.rect_of(window)` / `s.pane_rect(name)`
   are relative to the client area, in physical pixels.
4. Undo what the shot changed (`try` / `finally`: hide the pane, close the tab, undo the
   edit) — the next shot starts from the base state.
5. Run it, look at the PNG, reference it from a user page as
   `![what it shows, for screen readers](images/my-shot.png)` and commit both.
   `tests/ui/test_docs.py` checks that every referenced image exists and has alt text, that
   every image in `docs/user/images/` is made by a shot and shown by a page, and that every
   shot's image exists.

Not covered yet: code review threads and the MicroPython REPL (they need a fake forge /
board in the script).
