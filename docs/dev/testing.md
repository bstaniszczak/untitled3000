# Testing and benchmarks

| Kind | Where | Notes |
|---|---|---|
| Unit (no wx) | `tests/core/` | pure logic; fast; write tricky logic test-first |
| Test vectors | `tests/vectors/<area>/<name>.json` | language-neutral JSON test cases for pure logic (fuzzy, jsonc, keymap, when, selection, semver, ignore, positions, textpos, plugin manifests, find, settings, diff rows): plain data any tool or language can run (the Python suite runs them through `test_vectors.py`); schema, units and loader: [`tests/vectors/README.md`](../../tests/vectors/README.md) — new / changed pure-logic behaviour gets vectors in the same commit |
| Architecture guard | `tests/test_no_wx.py` | imports every `core`/`services` module with wx blocked |
| API purity guard | `tests/test_api_purity.py` | the plugin API stays dependency-free and self-contained: `api/**` and `core/disposable.py` (plus the package `__init__`s on the way) import only the standard library and each other — every import read with `ast`, nested and relative ones included |
| GUI smoke | `tests/ui/test_smoke.py` | real `MainFrame` via the `u3k` fixture (isolated `U3K_HOME`) |
| Docs guard | `tests/ui/test_docs.py` | commands/settings/context keys documented; generated docs current |
| Manual e2e | `tests/manual/*.py` | real OS input (needs a focused window); run by hand |
| Doc screenshots | `tools/gen_screenshots.py` | regenerates `docs/user/images/`; run by hand ([screenshots](screenshots.md)) |
| Benchmarks | `bench/*.py` | print measured values vs budgets; exit code 2 when over budget |

## GUI test tips

- `u3k` fixture = a shown `MainFrame` with built-in commands; `pump(lambda: cond)` runs the
  event loop until `cond()` (background results arrive via the dispatcher).
- Keyboard focus is unreliable in tests (the window may not be in the foreground) —
  monkeypatch `frame.context_keys` to force `editor_focus` (see `_editor_focused`), or call
  commands directly with `frame.run_command(...)`.
- Window **activation** is not the test's either: the quick panel closes when it is
  deactivated and the focus is elsewhere, and under load a late activation (the new main
  frame's own) can close it at a random point. Don't `pump` for state that is set
  synchronously (`palette.IsShown()` right after a command) — `pump` dispatches pending
  events before it checks — and when a test needs the panel to stay open, neutralise
  `QuickPanel._maybe_dismiss` (see `tests/ui/test_folder_picker.py`).
- Background results that a test wants to arrive *late* come from a gated fake (a
  `threading.Event` the fake waits on in an executor), released by the test, then
  `pump(until the result was handled)` — never a fixed `pump(lambda: False, timeout=…)`.
- Feed synthetic key events with `wx.KeyEvent(wx.wxEVT_CHAR_HOOK)` +
  `frame._on_char_hook(evt)` to test routing; real typing (incl. AltGr) only in
  `tests/manual/keys_typing.py`.
- Write test files with `write_bytes` when line endings matter (`write_text` converts `\n` to
  CRLF on Windows).
- Mark views clean (`view.SetSavePoint()`) at the end so closing doesn't prompt.
- Answer modal questions with the `answers` fixture (`Answers` in `tests/ui/conftest.py`
  monkeypatches `ui/dialogs.py`); the `trash` fixture replaces `send2trash.send2trash` with
  a recorder so tests never fill the real Recycle Bin. Inline tree edits: `sidebar.end_label_edit(text)` (None =
  Esc) closes the native label editor as a user would.

## Performance budgets

| Budget | Script | Target |
|---|---|---|
| Cold start → first idle | `bench/startup.py` | < 1.5 s |
| Keystroke → paint (1 MB / 5 MB file) | `bench/keystroke.py [MB]` | p95 < 16 ms |
| Goto Anything per keystroke (50k files) | `bench/goto_anything.py` | < 50 ms |
| Project switch (warm) | `bench/project_switch.py` | < 200 ms |
