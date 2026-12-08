# S0 spike: an animated, click-through effect layer over a StyledTextCtrl, and a view shake

Throwaway code (stream C1 of Plugin API 1.7). Standalone wxPython scripts, no editor needed.
Run from the repo root, one at a time, with `--auto` (types 30 characters per second at the
caret; each character spawns one sprite that lives 1 s, so about 30 are live at once; the
cap is 32):

```
uv run python spikes/effects_overlay/a_paint_after.py --auto --mode clientdc   # or --mode overlay
uv run python spikes/effects_overlay/b_sibling.py     --auto [--layered]
uv run python spikes/effects_overlay/c_popup.py       --auto [--clickthrough]
uv run python spikes/effects_overlay/d_shake.py       --how move|margin|xoffset   # F5 / Enter shakes
```

Common switches: `--seconds N` (quit by itself), `--tech gdi|directwrite` (Windows Scintilla
rendering; the editor defaults to directwrite), `--wrap`. Each script prints, every 2 s, the
time its per-frame code took (`tick`) and the gap between two 16 ms timer ticks (`gap`), and
says "idle: timer stopped" when the last sprite is gone (the idle rule). These numbers do
**not** show when pixels reach the screen: flicker and tearing are for your eyes.

## Status: nothing here was run

The author's local time was outside 00:00-07:00, when GUI scripts must not be started on the
owner's machine. Everything below is **reasoned from the wx / Scintilla documentation and the
editor's own source**, not measured. The scripts compile (`py_compile`); the three overlay
candidates differ mostly in what the click-test below should confirm or kill.

## Facts from the editor's source (checked, not guessed)

- The Scintilla window is drawn with Direct2D (`technology: directwrite`, the default) and
  paints over **its own child windows**; that is why the sticky-scroll panel
  (`ui/editor/sticky.py`) is a *sibling* in the editor's parent, raised over the view, and
  `EditorView.__init__` calls `platform.clip_siblings(hwnd)` (Windows only; sets
  `WS_CLIPSIBLINGS`, "wx's CLIP_SIBLINGS flag does not reach a Scintilla control's window").
  The panel is opaque and forwards only the wheel.
- The editor has a minimap (another STC on the same document) and the sticky panel next to the
  view: an effect layer must sit above the view but may leave them alone.
- The editor window's position text is in client coordinates of the STC window
  (`PointFromPosition`), which is what `View.point_of` returns.

## Candidates

### (a) Paint after Scintilla (`EVT_STC_PAINTED` + `ClientDC` / `wx.Overlay`)

- Needs a Scintilla repaint of the area under the sprites **every frame** (to erase the old
  pixels), so effects cost one editor paint per frame; with wrapping and a large window a
  paint is not free, and in Direct2D mode the paint is one `EndDraw`, after which our GDI draw
  on the same HWND is a second, visible step: **expected visible flicker** (text updated, sprite
  missing for a moment) on Windows.
- `wx.Overlay` is the documented way to do this on GTK / macOS (a native overlay / transparent
  layer) and on MSW it emulates it by saving and restoring the window area (more copying). Its
  behaviour with Scintilla's own invalidation is the thing to test.
- Click-through is free (no extra window), z-order trouble is none, sticky panel stays above
  (a sibling is above the view; our pixels are only inside the view's own client area, so the
  sticky panel and the minimap are untouched).
- Risk: depends on Scintilla firing `PAINTED` after every paint (it does) and on the toolkit
  letting a `ClientDC` outside a paint handler draw (GTK 3 and macOS: unreliable / no-op;
  wx docs recommend `wx.PaintDC` or overlay there).

### (b) A transparent sibling window over the view

- The precedent exists (`StickyPanel`), so the z-order / clipping plumbing is known on Windows.
- Transparency is the problem: on **macOS and GTK (composited)** `BG_STYLE_TRANSPARENT` works
  for child windows; on **Windows** a child window is opaque unless `WS_EX_LAYERED` is set
  (child layering works from Windows 8; with a colour key that is cheap, per-pixel alpha needs
  `UpdateLayeredWindow` which wx does not expose). That would be a few lines in
  `untitled3000/platform/` (like `winclip`). The script has `--layered` (colour key, ctypes) to
  test it.
- The layer covers the whole editor, so it must forward mouse events (the script does, by
  `ProcessEvent` on the editor): drag selection and `capture` behaviour must be checked.
  Windows' `HTTRANSPARENT` (WM_NCHITTEST) would be the clean answer but needs a window-procedure
  hook (ctypes subclassing) - more fragile than forwarding.
- Repaint cost: invalidate only the sprites' rectangles (the script refreshes everything for
  simplicity).

### (c) One small shaped / layered top-level popup per effect

- Genuinely transparent on all three OSes (shape or layered attributes) and click-through can be
  had with `WS_EX_TRANSPARENT` (Windows) / shape (GTK X11) / `setIgnoresMouseEvents` (macOS;
  not exposed by wx, would need pyobjc / ctypes).
- 30 windows moved every 16 ms is the most expensive option (one `SetWindowPos` each plus a
  repaint per frame change), they are top-level: they follow the editor window badly when it is
  moved or resized, appear above other applications unless parented / hidden on deactivate, show
  in Alt-Tab on some setups, and **Wayland forbids programs positioning top-level windows**
  (GTK under Wayland would simply not work). **Not recommended**.

## Recommendation (to be confirmed by the click-test)

**E2 (effect layer): (a) with `wx.Overlay` as the first attempt, (b) as the fallback.**
Reasons: no extra window, no hit testing problem, no z-order interplay with the minimap and
sticky panel, and it works on GTK/macOS through the overlay API designed for exactly this. If
the click-test shows flicker with `--tech directwrite` on Windows (the likely failure), use
(b) on Windows only: a raised sibling made layered with a few lines in `platform/` (colour key,
black = clear) and mouse forwarding, and keep (a) for macOS / GTK. Do not build (c).

Rules for either, to be built into the editor stream:

- **Idle rule**: a 16 ms timer exists only while an effect is live; the last one gone stops
  the timer and invalidates the last area once; no timer, no repaint, no overlay when nothing
  is live (the scripts print "idle: timer stopped").
- **Cap 32** live effects (`MAX_LIVE`); a new one beyond it is dropped (or replaces the oldest;
  decide in E2).
- **Large files**: `View.point_of` and the event stream work in large files; the layer should
  be **off** in large files (`EditorView.is_large()`: an extra repaint per frame on a degraded
  editor is the wrong trade) - the API calls then do nothing.
- **Off switch**: `editor.plugin_effects = false` or the OS "reduce motion" preference
  (`core/plugin_effects.policy`) turn effects and shake off: the API stays, the calls do nothing
  (no exception: a plugin cannot tell and need not care).
- **Fallback "effects off on platform X"**: if the click-test fails on an OS (e.g. GTK under
  Wayland for (c), flicker for (a) on a given toolkit), the layer reports unavailable, the
  calls are no-ops and one log line says why; nothing else changes.
- Coordinates: sprites are positioned from `View.point_of` (client coordinates of the editor
  window); recompute on scroll / resize (events: `EVT_STC_UPDATEUI` with `STC_UPDATE_V_SCROLL`,
  size) or let the effect keep the document position and recompute per frame (cheap).

**E3 (shake): move the editor widget inside its parent (`--how move`), together with its
sibling panels (minimap, sticky panel), +/- 4-8 px, decaying over 250-400 ms, restoring the exact
rect at the end (and on any `EVT_SIZE` arriving meanwhile).** It touches neither the
document, nor the undo stack, nor selections, nor the scroll position. The exposed strip shows
the page's background (set it to the editor's background colour while shaking). Alternatives:

- `SetMarginLeft` jiggle: horizontal only, forces a re-layout of the text area on each step
  (wrapping recomputed!), and must be restored - worse.
- `SetXOffset`: clamped at 0 (cannot go left of the text), changes the horizontal scroll the
  user sees and fires scroll notifications - worse.
- `SetFirstVisibleLine`: a line (16 px) at a time and a real scroll - no.
- Shaking the top-level frame: moves every pane (and fights window managers) - no.

Bounds for E3: amplitude <= 8 px, duration <= 400 ms, one shake at a time (a new one
extends / restarts), no timer when idle, off in large files, off with reduce motion /
`editor.plugin_effects=false`; a shake in a floating or maximised window works the same;
Wayland is fine (child window moves are in-process).

## What a person must click-test (30 simultaneous sprites while typing)

On **each** of Windows 11, Ubuntu (GTK3, X11 and, if available, Wayland) and macOS:

1. `a_paint_after.py --auto --mode clientdc` then `--mode overlay` (Windows: also
   `--tech gdi`; also `--wrap`): flicker? sprites left behind after typing stops? p95 `gap`?
   CPU use in the task manager while it runs? does the timer stop ("idle")?
2. `b_sibling.py --auto` (Windows also `--layered`): is the editor visible through the layer?
   Can you still click, drag-select and scroll with the wheel while sprites are live? Does the
   caret keep blinking and the keyboard focus stay in the editor?
3. `c_popup.py --auto` (Windows also `--clickthrough`): focus stolen? taskbar / Alt-Tab
   entries? follows the window when moved? (Wayland: does it position at all?)
4. `d_shake.py --how move`, then `margin`, `xoffset`: tearing? the printed rect equals the old
   one? (Run with a split view / the real editor later to see the siblings.)

Write down for each: OS, toolkit / technology, flicker (none / slight / bad), gap p95,
"works / does not work". The decision rule: pick the first candidate in the recommendation
order that is flicker-free and click-through on that OS; none: effects off there.
