# Web views

The editor shows HTML in four places: the Markdown preview ([markdown-preview](markdown-preview.md)),
the terminal ([terminal](terminal.md)), the **diff view** ([diffview](diffview.md): the editor's
own page `data/webview/diff/` served like a plugin page by a `WebPage` in a `DiffTab`, host label
`diff`) and **plugin pages** — a plugin's own HTML / JS UI in a
dockable pane or a modal dialog (Plugin API 1.2.0, [plugins → Web views](plugins.md#web-views-api-120))
or as the preview of a tab ([plugins → Preview providers](plugins.md#preview-providers-and-tab-toolbars-api-120)).
All of them host a `wx.html2.WebView`: WebView2 (Edge) on Windows, WebKitGTK on Linux,
WKWebView on macOS.

```
ui/webview/__init__.py   backend, availability, missing-runtime text, WebView2 data folder,
                         the script message handler (lifetime fix), retiring a web view
                         (macOS), run_script (no eval)
ui/webview/keys.py       editor shortcuts pressed in a page (keyboard hand-back)
ui/webview/assets.py     AssetSite / make_handler: a plugin's web/ folder over a URL scheme
ui/webview/page.py       WebPage: one plugin page + the u3k.js bridge (panes, dialogs, tabs)
ui/plugins/web.py        PaneSurface, DialogSurface, WebPanes: the plugin API on top
ui/plugins/previews.py   a tab's preview page (preview providers), PreviewSurface
ui/diffview/tab.py       DiffTab: the diff page (data/webview/diff) in a notebook tab
core/webview.py          the pure rules: paths, MIME, origins, CSP, envelope, theme, keys
data/webview/u3k.js      the page side of the bridge (window.u3k)
platform/webview.py      native calls: scripts without eval(), WebKitGTK scheme security
```

## Shared helpers (`ui/webview/`)

- `webview_backend()` — `WebViewBackendEdge` on Windows (wx's default there is the old IE
  engine), the platform default elsewhere. `webview_available()` — False when wx's web view
  library cannot load (Linux without WebKitGTK) or the backend is missing (Windows without
  the WebView2 runtime); then a surface shows `missing_webview_text("This pane")` instead.
- `use_data_folder(path)` — WebView2's profile in `<data>/webview2`
  (`WEBVIEW2_USER_DATA_FOLDER`, read when the first web view of the process starts).
- `add_script_handler(owner, web, handler)` — `AddScriptMessageHandler("wx")` **before**
  `LoadURL` (else the page's first message is lost) and removed again while the view still
  exists when `owner` is destroyed: WebKit's handler keeps a raw pointer to the view, a late
  message crashed macOS.
- `retire_web_view(web)` — macOS: called from the owner's `EVT_WINDOW_DESTROY` (by
  `WebPage`). WKWebView outlives wx's window — the page keeps running — and a request to
  a custom scheme (a plugin page's `u3k://` assets, even the first one of a `LoadURL` just
  before the destroy) reaches wx's `WebViewCustomProtocol` through a raw pointer to the
  `wxWebViewHandler`, which wx deleted with the window: a crash on a later event pump
  (keeping the Python handler alive does not help — `RegisterHandler` hands it to C++).
  So the web view moves to a hidden parking frame, loads `about:blank` and is destroyed
  200 ms after that load (5 s at most); the parking frame goes when it is empty. A parked
  view's end is known from its own `EVT_WINDOW_DESTROY` — not `bool(web)`: a
  `WebView.New` object is not sip's subclass, its wrapper looks alive after wx deleted it —
  and a parking frame on its way out (top-level deletion waits for idle time) is forgotten
  at once, so a view retired meanwhile gets a new frame instead of dying with the old one.
  Other platforms: False, the view goes with its window.
- `run_script(web, script)` — fire and forget. Never the synchronous `RunScript` (it waits
  forever inside a web view message handler or a nested event loop). Linux / macOS: the
  script goes straight to the engine (`platform/webview.py`), because wx wraps scripts in
  `eval()` and pages without `'unsafe-eval'` in their CSP refuse that.

The Markdown preview and the terminal keep their own pages (`file:` URLs, one shell loaded
once) and use only these helpers; `ui/preview.py` re-exports the old names.

## Plugin pages: serving the files (`assets.py`)

**Decision** (spike `spikes/s09_web_assets.py`, measured on Windows; Linux / macOS:
`tests/ui/test_webview_assets.py` on CI): a `wx.html2.WebViewHandler` for a custom URL
scheme, created with the web view in two steps (`WebView.New(backend)`,
`RegisterHandler`, `Create(parent)` — WKWebView needs the handler before the view exists).

| Engine | Page URL / origin | The handler receives |
|---|---|---|
| WebView2 | `https://<plugin>.u3k/<path>` — wx maps a handler to a virtual https host (`SetVirtualHost`) | `u3k:<path>` |
| WKWebView | `u3k://<plugin>/<path>` (`WKURLSchemeHandler`) | the URL |
| WebKitGTK | `u3k<n>://<plugin>/<path>` — **one scheme per web view** | the URL |

- Why not `file:`: WebView2 refuses ES modules (and `fetch`) from `file://` pages.
- Why not WebView2's `SetVirtualHostNameToFolderMapping`: not exposed by wxPython (it would
  take COM calls through `GetNativeBackend()` with hand-written vtable offsets), Windows only,
  and it serves a whole folder without our checks or HTML injection; WebKit has no
  equivalent but a scheme handler anyway.
- Why not a loopback HTTP server: an open port, a token, a thread — and every local
  process could probe it. The handler needs none of that.
- WebKitGTK: wx registers the scheme on the **shared** `WebKitWebContext` with the
  registering view as the callback's data (`webview_webkit2.cpp`), so a second view with
  the same scheme would answer through the newest — or an already destroyed — view.
  Hence a fresh `u3k<n>` per view. wx also does not register the scheme as secure /
  CORS-enabled; `platform.webview.register_secure_scheme` does (`webkit_security_manager_*`)
  so modules, `fetch` and workers behave as on the other engines.
- Each plugin gets its own host (`core.webview.host_label`: `sql_client` → `sql-client`),
  so its pages cannot read another plugin's files, `localStorage` or IndexedDB. The label
  is different for every name: `abc_` or a 64-character name (which a plain `_` → `-` would
  give the same label as `abc` / its 63-character prefix) get `0` + a SHA-256 prefix — a
  label starting with a digit, which no plain name produces.

`AssetSite.respond(uri)` → `(bytes, content type)` or None (the engine answers with an
error; WebView2 shows status 500):

1. `core.webview.uri_path` + `asset_path`: query / fragment dropped, percent-decoded, and
   refused when it is not a plain relative path — `..`, `.`, empty segments, backslashes,
   `:`, drive letters, control characters, invalid UTF-8 (the engines normalise `../x`
   themselves; encoded tricks such as `%2e%2e` or `..%5C` are caught here).
2. `__u3k/u3k.js` → the bridge: `window.__u3kBoot = {…};` + `data/webview/u3k.js`. Anything
   else under `__u3k/` is refused (a plugin's own `web/__u3k/` folder is never served).
3. The file inside the root (the plugin's `web/` folder), checked again after `resolve()` —
   a symlink out of the folder is refused.
4. Content type by suffix (`core.webview.MIME_TYPES`): JavaScript (`.js`, `.mjs`) as
   `text/javascript` (module scripts need a JavaScript type), `application/wasm`, fonts,
   images, `model/gltf-binary` … unknown: `application/octet-stream`.
5. HTML: `inject_head` puts `<meta http-equiv="Content-Security-Policy">` and
   `<script src="/__u3k/u3k.js">` first into the document's `<head>` as the parser sees it —
   after a BOM, comments, the doctype and `<html>`, right after a `<head>` that comes next,
   else right there (the head is implied) — before any of the page's scripts. A `<head>` in
   a comment, a script or after other content is never taken for it.

The handler runs on the GUI thread (all three engines call it there) and reads files
synchronously — fine for a plugin's own files; a several-MB wasm module costs a few
milliseconds once per page load.

Measured (Windows 11, WebView2, wxPython 4.3.2): first page ~700 ms including the WebView2
start (≈ 0.4 s of it is the engine), a second page ~45 ms. ES module import, `fetch` of
JSON and wasm, `WebAssembly.instantiate` only with `'wasm-unsafe-eval'`, `fetch("https://…")`
blocked by `connect-src`, `../secret.txt` / `%2e%2e/secret.txt` refused.

### Content Security Policy

`core.webview.build_csp(origin, wasm=…)`, with `own = 'self' <origin>` (spelled out: custom
schemes):

```
default-src own; script-src own ['wasm-unsafe-eval']; style-src own 'unsafe-inline';
img-src own data: blob:; font-src own data:; media-src own data: blob:; connect-src own;
worker-src own blob:; object-src 'none'; frame-src 'none'; base-uri own; form-action 'none'
```

- No network: `connect-src` is the plugin's own origin; no `https:` source anywhere.
- No `eval`, no inline scripts (`<script>` without `src`, `onclick=` attributes): put code
  in files. Inline styles are allowed (UI libraries set `style=`).
- WebAssembly: only when the manifest says `"web": {"wasm": true}` — adds
  `'wasm-unsafe-eval'` (compiling wasm), never `'unsafe-eval'`.
- A page may add its own stricter `<meta>` CSP; both apply. It cannot loosen ours.

## The bridge (`data/webview/u3k.js`)

Injected first, so `window.u3k` exists for classic scripts and ES modules alike:

| Page | |
|---|---|
| `u3k.post(msg)` | → the plugin's `on_message` handlers (JSON value; ≤ 4 MB as JSON) |
| `u3k.postBlob(name, blob)` → Promise | (API 1.3.0) binary data — a `Blob`, `ArrayBuffer` or typed array, ≤ 64 MiB — → the plugin's `on_blob(fn(name, bytes))` handlers; resolves once every chunk is sent, rejects (`TypeError` / `RangeError`) for a bad name, type or size |
| `u3k.onMessage(fn)` → unsubscribe | `surface.post(msg)` arrives as `fn(msg)`; messages that arrive before the first handler wait for it |
| `u3k.state`, `u3k.setState(obj)` | the saved state (panes: kept in the session; ≤ 512 KB) |
| `u3k.data` | dialogs: the `data` of `web_dialog`; else `null` |
| `u3k.close(result)` | dialogs: end with `result` (once; Escape → `close(null)`) |
| `u3k.theme`, `u3k.onTheme(fn)` | `{name, dark, vars}`; the variables are set on `<html>` with `data-theme="dark|light"` and `color-scheme` |
| `u3k.isDialog` | |

Editor → page (`run_script`, queued until `ready`): `u3k._receive(msg)`, `u3k._theme(theme)`,
`u3k._capture(on)`.

**Timing in the page.** The bridge sends `ready` as soon as it has run — first thing in
`<head>`, before the page's own scripts and before `<body>` is parsed — and the editor then
delivers what it queued. Messages that arrive before the first `u3k.onMessage` handler wait
in the page, and **handlers may run immediately on registration with queued messages**:
the first `u3k.onMessage(fn)` calls `fn` for each of them inside the call. A classic
`<script>` in `<head>` that registers its handler at once therefore sees them before the
elements of `<body>` exist — register in `DOMContentLoaded` (or use `type="module"` /
`defer`, which run after parsing), or look elements up inside the handler and guard them.

Page → editor: `window.wx.postMessage(JSON.stringify({u3k: 1, type, …}))`, validated by
`core.webview.parse_page_message` (size, envelope, type, fields; refused ones are logged):
`ready` · `message {data}` · `state {data}` · `close {data}` · `key {key}` ·
`focus {data: bool}` · `error {data: {message, source, line}}` (uncaught errors, unhandled
rejections and CSP violations — at most 20 per page load, written to the Plugins log) ·
`blob {data: {id, name, seq, count, size, chunk}}` (API 1.3.0).

**Blobs** (`u3k.postBlob`). A page message is at most 4 MB, so larger binary data travels
in **chunks over the same bridge**: 1 MiB of the blob per `blob` message, base64
(`FileReader.readAsDataURL` of a `Blob.slice`; `arrayBuffer` + `btoa` where there is no
`FileReader`), one after another, the next read only after the previous one was sent. Each
transfer has an id (random per page, so the pages of a pane in several windows never
clash); `count` = ceil(size / 1 MiB), at least 1. `core.webview.BlobAssembler` puts them
back together — one per page; `ready` (the page reloaded) drops unfinished transfers —
and checks order, sizes, base64 and limits (64 MiB, 8 transfers at once); a broken
transfer is dropped and noted in the Plugins log, a finished one goes to the surface's
`on_blob` handlers as `bytes` on the GUI thread. A `POST` to a per-page upload route of the
custom scheme would avoid base64, but wxPython's `WebViewHandler` exposes only `GetFile(uri)`
(no request method, no body), so the bridge it is: no network, the CSP is unchanged.

### Theme variables

`core.webview.theme_vars` — always the full set, from the editor theme's `ui` colours or the
dark / light defaults: `--u3k-bg`, `--u3k-fg`, `--u3k-muted`, `--u3k-border`,
`--u3k-accent`, `--u3k-selection`, `--u3k-hover`, `--u3k-panel-bg`, `--u3k-panel-fg`,
`--u3k-input-bg`, `--u3k-input-fg`, `--u3k-error`, `--u3k-warning`, `--u3k-info`,
`--u3k-success`, and the fonts `--u3k-font` / `--u3k-font-size` (the system UI font) and
`--u3k-mono` / `--u3k-mono-size` (`editor.font_face` / `editor.font_size`). Pushed again on
every theme change.

### Keys (`keys.py`)

A focused page keeps typing, Tab, Enter, Escape, arrows / Home / End / Page Up / Down /
Backspace / Delete with any modifier, and Ctrl+A / C / V / X / Z / Y
(`core.webview.page_owns_key`). Every other key the editor binds — Ctrl+Shift+P, the first
key of a chord (Ctrl+K), Ctrl+W, Ctrl+Tab, Ctrl+Page Up / Down, F-keys, Alt+digits — is the
editor's:

- **Windows**: WebView2 runs in its own process; the window's key hook never sees the page's
  keys. The bridge gets `editorKeys` (`core.webview.editor_keys` over the key map's first
  keys) and posts `key` messages; `keys.page_key` feeds them to the window's resolver. After
  a chord's first key the page is told to *capture* (forward everything) until the chord is
  complete. A page keeps a key for itself with `event.preventDefault()` in its own
  `keydown` handler (the bridge listens in the bubble phase on `window`).
- **Linux / macOS**: `MainFrame._on_char_hook` sees the keys first and asks the web view's
  `owns_key` (= `page_owns_key`).
- Dialogs are modal: no hand-back; Escape closes them.

## `WebPage` (`page.py`)

One web view with one plugin page; reusable wherever a page goes (a pane, a dialog, an
editor tab). The owner passes `root` (the plugin's `web/`), `entry`, `label`, `boot()` (the
bridge's start data), `on_event(PageMessage)` and `key_frame()` (the window for the key
hand-back; None in dialogs).

- `ensure_built()` creates the web view (first show only) — never at startup. Without an
  engine it shows the missing-runtime text and returns False; `send` then returns False
  (the owner logs "messages dropped" once).
- `send(json_text)` / `apply_theme(json_text)` queue until the page's `ready` (the newest
  1000); `reload()` loads the page again (boot data read anew) and drops the queue.
- Navigation stays on the plugin's origin. A web link (`http(s)` / `mailto`) the user
  clicks opens in the system browser: the bridge (`u3k.js`, capture phase) gives such a link
  `target="_blank"`, so the engine reports a new window with the user's gesture
  (`GetNavigationAction() == WEBVIEW_NAV_ACTION_USER`). Navigation away and `window.open`
  from script without a click, and any other scheme, are refused (logged).
- `key` messages count only while the page has the keyboard (`has_focus(FindFocus())`, and
  only on Windows — elsewhere the window's key hook sees the keys): a page in the background
  cannot type editor shortcuts.
- Browser accelerator keys (F5, Ctrl+F, Ctrl+P) are off; the context menu and developer
  tools only with `plugins.web_dev_tools`.

## Plugin surfaces (`ui/plugins/web.py`)

- **Panes** (`ctx.web_pane`): one `PaneSurface` per `<plugin>.<id>`; in every window an AUI
  pane `plugin.<plugin>.<id>` whose window is a `WebPage`, a *View* menu entry
  (`plugins.toggle_pane` with `{"pane": key}`) and a theme hook. The web view is created when
  the pane is first shown (also right after the plugin starts when the saved layout shows
  it). `post` goes to every window's page, `on_message` / `on_blob` hear all of them (each
  window's page has its own `BlobAssembler`).
  - **Layout**: a plugin's pane exists only while the plugin runs. `PaneManager` keeps the
    perspective part of an absent pane (from a loaded layout, or when it is removed) and
    writes it back into every saved layout, so its dock / row / size / floating position
    survive restarts and disabling (`core/pane_layout.py`).
  - **State**: one value per pane in `PluginUI.web_states`, saved in every window's session
    as `misc.web_panes` and read back when a session is restored (a pane that exists keeps
    its own).
  - `plugins.toggle_pane` without `pane` lists the panes; with the key of a pane whose
    plugin is not running it starts the plugin first.
- **Tab previews** (`ctx.preview_provider`, `ui/plugins/previews.py`): one `WebPage` per
  tab, a child of the tab's splitter, made by `PluginPreviewContent` the first time the
  tab's preview is shown (the layouts are the editor's, `ui/editor/previews.py`). Its
  `PreviewSurface` keeps the state in the tab's preview state (saved with the tab,
  `ViewState.preview`), not in `misc.web_panes`. Theme pushes come from the tab's
  `configure`; the key hand-back is the same as for panes.
- **Visibility** (API 1.3.0, `WebSurface.visible` / `on_visible`): a pane is visible while
  AUI shows it, its `WebPage` is on screen (`IsShownOnScreen`: not hidden behind another
  tab of its dock) and its window is not minimised — in any window; a tab's preview while
  its session is shown (not collapsed / on *Edit*), its tab is the selected one of its
  group (`PagePreview.tab_shown`) and the window is not minimised; a dialog until it
  closes. What may change it — `frame.ext.on_layout_change` (pane toggles, layouts),
  `EVT_SHOW` of the page (and of the preview's tab, switched by the notebook),
  `EVT_ICONIZE` of the window, a preview shown / hidden — calls
  `_Base._visibility_changed`, which posts one `post_latest` check per surface; the
  handlers hear only a real change (the value when the first handler was added is the
  starting point), each guarded (an exception goes to the Plugins log).

  - **Declared panes** (`contributes.panes`, `PaneContribution` in
    `core/plugin_manifest.py`): while the plugin contributes, `PluginContributions.menu_contributions`
    adds their *View* entries and `WebPanes.titles` lists them, so both work before the
    plugin runs. Activation ends with `WebPanes.create_declared` (the declared panes the
    plugin did not make in `activate`); `ctx.web_pane` of a declared id returns the existing
    pane or makes it with the manifest's values as defaults. Such a `PaneSurface` adds no
    View entry of its own (`menu=False`). After a layout is loaded (the window's
    `WorkspaceHook.shown`, not for a warm workspace) `PluginContributions.restore_declared_panes`
    starts an inactive plugin whose declared pane the layout shows
    (`PaneManager.absent_shown` → `core/pane_layout.part_shown`: the part's `state=` without
    wxAUI's hidden bit), 0.3 s later.
- **Dialogs** (`Window.web_dialog`): a `wx.Dialog` with a `WebPage`, shown with `Show()`
  while a `wx.WindowDisabler` disables the other windows — modal for the user, but no
  nested event loop: the plugin's call returns at once. The result is a
  `concurrent.futures.Future` (`await dialog` wraps it for asyncio; `then(fn)` calls back on
  the GUI thread). `u3k.close(result)`, Escape (page or dialog), the close button and the
  plugin stopping finish it (the last three with None); the dialog is destroyed after the
  message handler unwinds. On close the visibility handlers hear `False` at once. macOS:
  the disabler also begins a modal session on the event
  loop that is active when it is made and ends it there; `modal_disabler` gives it the
  app's main loop (none outside `MainLoop`, i.e. in tests: no session). A dialog opened
  during a short-lived nested loop (a synchronous script call while a web view is built, a
  native modal dialog) and closed after it would otherwise end a session on a loop that is
  gone — a crash.

## Testing

- Pure rules: `tests/core/test_webview.py`, `tests/core/test_pane_layout.py`, vectors
  `tests/vectors/webview/*`, `tests/vectors/pane_layout/*`, `plugin_manifest/web`.
- The bridge under node with a fake DOM: `tests/core/test_u3k_js.py` (skipped without node).
- What a page serves, without a web view: `tests/ui/test_webview_site.py`; the plugin
  bookkeeping over a fake host: `tests/ui/test_plugin_web_model.py`.
- Real web views (GUI, CI on Windows / Linux / macOS): `tests/ui/test_webview_assets.py`
  (modules, fetch, wasm, CSP, two views at once), `tests/ui/test_plugin_web.py` (the fixture
  plugin `tests/plugin_fixtures/webdemo`: pane, dialog, state, layout, keys, blobs).
