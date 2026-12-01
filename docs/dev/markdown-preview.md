# Markdown preview

The preview has two halves:

- **Rendering, in Python** (`core/markdown/`, wx-free, tested): Markdown text → an HTML body
  fragment with source-line attributes, heading slugs, highlighted code and Mermaid blocks;
  link classification for clicks.
- **The page, in a WebView2** (`data/preview/`): a static shell loaded **once**, then driven
  only by `RunScript` calls into a small JS API (`window.U3K`). The page talks back with
  `window.wx.postMessage(JSON)`.

The first page load takes ~350–450 ms (measured), so the UI keeps one shell alive and swaps
documents through `U3K.setDocument`. Updating the same document patches only the top-level
blocks that changed, so images and rendered diagrams stay put and there is no flicker.

```
editor text ──(debounced, executor)──► render(text, base_dir) ─► Rendered
Rendered.payload(key) ──► script_call("U3K.setDocument", …) ──► WebView.RunScript
page scroll / link / task click ──► window.wx.postMessage ──► EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED
```

## Python API (`untitled3000.core.markdown`)

```python
render(text: str, *, base_dir: Path | None = None, options: RenderOptions | None = None) -> Rendered
classify_link(href: str, current_file: Path | None = None) -> LinkTarget
theme_vars(theme: Theme | None, *, font_family=None, font_size=None,
           mono_family=None, mono_size=None) -> dict          # argument for U3K.setTheme
script_call(function: str, *args) -> str                      # "U3K.setDocument({...})"
toggle_task(line_text: str) -> tuple[int, str] | None         # (char index, "x" | " ")
shell_url() -> str   shell_path() -> Path   preview_dir() -> Path
slugify(text) -> str   filter_raw_html(html) -> str
```

`RenderOptions` (frozen; parsers are cached per options value):

| field | default | meaning |
|---|---|---|
| `html` | `True` | raw HTML allowed (filtered, see below); `False` escapes it |
| `linkify` | `True` | bare URLs / `www.` become links |
| `breaks` | `False` | single newline → `<br>` |
| `typographer` | `False` | smart quotes, dashes |
| `highlight` | `True` | Pygments for fenced code |
| `highlight_max_chars` | `200_000` | larger blocks are plain |
| `front_matter` | `"table"` | `"table"` (small muted table; raw `<pre>` if not flat `key: value`) or `"hide"` |
| `task_toggle` | `False` | checkboxes clickable → `toggle_task` messages; else `disabled` |

`Rendered` (frozen): `html` (body fragment), `headings: tuple[Heading, ...]`
(`level`, `text`, `slug`, `line`), `has_mermaid`, `line_count` (`text.count("\n") + 1`, like
Scintilla), `title` (front matter `title`, else the first `# h1`, else `""`), `base_url`
(`file:///…/` of `base_dir`, trailing slash, or `""`), `front_matter: dict[str, str]`.
`Rendered.payload(key=None)` builds the `setDocument` object (`key` defaults to `base_url`).

`LinkTarget` (frozen): `kind` (`anchor` · `markdown` · `file` · `directory` · `external` ·
`mailto` · `unsupported`), `path` (normalised `Path` for local kinds), `fragment` (decoded,
no `#`), `url` (for external/mailto/unsupported), `query` (decoded, local links). It accepts
both the resolved `href` and the `raw` attribute from a `link` message and handles `%20`,
`file:///C:/…`, `file://localhost/…`, `file://server/share/…` (UNC), `C:\x`, `C:/x`,
`c:%5Cx`, `/C:/x`, `..`, `?query`, `#fragment`, `\\server\share`. It never touches the file
system. Relative links without a `current_file` are `unsupported`. Markdown suffixes:
`MARKDOWN_SUFFIXES` (`.md`, `.markdown`, `.mdown`, `.mkd`, `.mkdn`, `.mdwn`, …). A link back to
the current file with a fragment comes out as `markdown` with that path — compare with the
current file to treat it as an in-page jump.

`directory` is only what the link claims (a trailing `/` or `\`, a last segment `.` / `..`):
a file named `setup.exe/` comes out as `directory` too. Never hand such a path to the system
(`wx.LaunchDefaultApplication` = ShellExecute / `open` would run it) before
`settle_directory(target, is_dir)` — a stat, run off the GUI thread — has confirmed it; a
target that is not a folder comes back as `file` / `markdown` (open it in the editor).
`is_network_path(path)` tells UNC / `//server` paths; `network_prompt(target, current_file)`
says whether a `file` / `markdown` / `directory` target must be confirmed first (`"file"` /
`"folder"`, None = no): it is on another computer than the current document. Ask before
any stat or read — on Windows touching `\\server` can send it NTLM credentials. All three
are pure (`is_dir` is injected).

### What `render` produces

- markdown-it-py preset `gfm-like2` (CommonMark + tables, strikethrough incl. `~x~`, linkify,
  task lists, alerts `> [!NOTE]`) + footnotes + YAML front matter (mdit-py-plugins).
- **Source lines**: every rendered block (`p`, `hN`, `ul`/`ol`/`li`, `blockquote`, `pre`,
  `table`/`tr`, `hr`, alerts, front matter) carries `data-line` / `data-line-end` — 0-based,
  end exclusive, straight from `token.map` (a list's range includes its trailing blank line).
  Not on raw HTML blocks (emitted verbatim — `<details>` may open and close in different
  blocks) and not inside the footnote section (it is moved to the end of the page, which would
  break the monotonic line order scroll sync relies on).
- **Headings**: GitHub slugs — lower case, letters/marks/digits/`_`/`-` kept (Polish letters
  stay: `## Kodowanie i końce linii` → `kodowanie-i-końce-linii`), spaces → `-`, duplicates
  `-1`, `-2`. An empty `<a class="header-anchor" href="#slug">` is prepended (CSS draws `#` on
  hover). `Rendered.headings` feeds an outline / "Go to heading"; `render.headings(text)`
  gives the same list from parsing alone (no HTML, no Pygments: the Outline pane uses it).
- **Code**: `<pre class="highlight" data-lang="py"><code class="language-py">` with Pygments
  CSS classes (never inline styles). Unknown language → escaped plain text. Aliases: `jsonc` →
  JSON5, `cmd` → batch, `shell`/`zsh` → bash. Colours: `data/preview/pygments.css`, generated
  by `uv run python tools/gen_preview_css.py` (dark: `github-dark`, light: `default`, scoped by
  `<html data-theme>`); a test fails when it is stale (e.g. after a Pygments upgrade).
- **Mermaid**: ` ```mermaid ` → `<pre class="mermaid">` with the source HTML-escaped;
  `has_mermaid` tells the page to load Mermaid.
- **Images**: local ones stay relative (resolved by `<base href>`), drive paths become
  `file:///C:/…`, `loading="lazy"`. **Remote images are never loaded**: `![alt](https://…)` is
  rendered as a dashed placeholder `<span class="u3k-remote-image">` with the alt text and the
  URL as a link (click → system browser).
- **Raw HTML** is allowed — it is local, trusted content, and READMEs use `<kbd>`,
  `<details>`, `<br>`, `<img width=…>`. It is filtered anyway (`filter_raw_html`): the GFM
  "disallowed raw HTML" tags and document-level tags (`script style iframe textarea title xmp
  noembed noframes plaintext base meta link object embed frame frameset applet form`) get
  `<` → `&lt;` so they show as text; inside tags (quoted values may contain `>`, `/`
  separates attributes as in `<img/src=…>`), event handlers (`onclick=` …), resource
  attributes that would load from another machine (`src`, `srcset` — any candidate —,
  `poster`, `background`, `data`, `href` / `xlink:href` except on `<a>` / `<area>`, … judged
  on the entity-decoded value by `_is_remote`: web URLs, `//host`, `\\host` and other
  slash / percent-encoded UNC forms, `file://host/…`), `style` with `url(` / `image-set(` /
  `@import` / a CSS escape, and SVG attributes with an external `url(…)` are renamed to
  `data-u3k-blocked-…`. `preview.js` applies the same policy again to the parsed DOM (see
  [Content Security Policy](#content-security-policy)); the CSP is the last line.
- `javascript:` / `vbscript:` / non-image `data:` links are dropped (markdown-it's validator);
  unlike markdown-it's default, `file:` links are kept.

Speed (this machine, Python 3.12): a 50 KB README-like file ~27 ms, the whole `docs/` folder
(17 files, ~100 KB) ~70 ms, a 1 MB file ~600 ms (linear). The UI renders debounced in the
executor, one render at a time (`MarkdownPreview._rendering`: an edit during a render asks
for one more when it ends), and drops stale results.

## The page (`data/preview/`)

| file | |
|---|---|
| `shell.html` | the page: CSP, `<base id="u3k-base">`, `<main id="u3k-content" class="markdown-body">` |
| `preview.js` | `window.U3K` + scroll sync, links, Mermaid loader (plain JS, no build) |
| `preview.css` | GitHub-like typography; all colours/fonts are `--u3k-*` variables |
| `pygments.css` | generated code colours, dark + light |
| `vendor/mermaid/` | Mermaid 12.4.0, vendored, unmodified; loaded only when needed |

Load it with `WebView.LoadURL(shell_url())` (a `file:` URL, so local images and our scripts
load). **Register the message handler first**: `AddScriptMessageHandler("wx")` must be called
*before* `LoadURL`, otherwise the `ready` message is lost (verified). Veto
`EVT_WEBVIEW_NAVIGATING` for anything but **exactly** the shell URL (`is_shell_url`: fragment,
query, percent escapes and — on Windows — case ignored; a `shell.html` anywhere else, say in a
cloned repository, has no CSP and would get the message bridge) — drag-and-drop of a file
onto the view would otherwise navigate away; the page itself never navigates.

### Host → page (`RunScript`, build calls with `script_call`)

Always through `MarkdownPreview.run_script` (fire and forget; it calls the shared
`ui.webview.run_script`): on Windows that is wx's `RunScriptAsync`; on Linux / macOS the
script goes straight to WebKitGTK / WKWebView (`platform/webview.py`), because wx wraps
scripts in `eval()` and the page's CSP forbids `eval` there. Results of scripts are therefore not available on Linux / macOS — the page
reports back with messages (`ready`, `rendered`, …) instead.

**`U3K.setTheme(vars)`** — `vars` is a flat object: keys starting with `--` are set as CSS
custom properties on `<html>` (`null`/`""` removes one, so the CSS default applies again);
`dark: bool` switches `<html data-theme="dark|light">` (CSS defaults, Pygments colours,
Mermaid theme — rendered diagrams are re-rendered when it changes). Use
`theme_vars(theme, font_family=…, font_size=…, mono_family=…, mono_size=…)`; numeric sizes are
points (`11` → `11pt`), strings pass through. Variables (`CSS_VARS`): `--u3k-bg`, `-fg`,
`-muted`, `-border`, `-link`, `-accent`, `-code-bg`, `-code-fg`, `-inline-code-bg`, `-quote`,
`-table-stripe`, `-selection`, `-mark`, alert colours `-note`, `-tip`, `-important`,
`-warning`, `-caution`, and `-font-family`, `-font-size`, `-mono-family`, `-mono-size`.
Missing ones fall back to the dark or light defaults in `preview.css`, so a light theme works
with nothing but `{"dark": false}`.

**`U3K.setDocument(doc)`** → number of top-level nodes replaced.
`doc = {html, baseUrl, lineCount, hasMermaid, title, key}` (= `Rendered.payload(key=…)`).

- `<base href>` := `baseUrl` (the Markdown file's folder, `file:///…/`), or the shell folder
  when empty; `document.title` := `title`.
- Same `key` as the current document → **patch in place**: top-level nodes are compared by
  their HTML with the `data-line` attributes stripped; the common prefix and suffix are kept
  (only their line attributes are updated), the middle is replaced, and the scroll position is
  kept. A different `key` → full replace and scroll to the top. Pass a stable key (the file
  path or buffer id); it defaults to `baseUrl`, which two files in one folder would share.
- Mermaid: when `hasMermaid` (or a `pre.mermaid` exists) the script
  `vendor/mermaid/mermaid.min.js` (resolved against `preview.js`, not the `<base>`) is added
  once; then each new `pre.mermaid` is rendered with `securityLevel: "strict"`,
  `suppressErrorRendering: true`, theme `dark`/`default`. SVGs are cached by source text, so
  an edit elsewhere does not re-render diagrams. A syntax error shows the message (in the
  caution colour) above the source.

**`U3K.scrollToLine(line)`** — editor → preview. `line` is a fractional 0-based source line
(e.g. first visible line + fraction). The y offset is interpolated: inside a block from its
`data-line` to `data-line-end` over its height, between blocks across the gap, after the last
block towards `(lineCount, document height)`. Nested blocks: the deepest one starting at or
before the line wins. No smooth scrolling. Scroll events in the next 150 ms are not reported
back (no echo).

**`U3K.lineAtTop()`** → the fractional source line at the top of the viewport (same
interpolation, inverted). Handy for restoring the editor position.

Block geometry is cached and invalidated on `setDocument`, resize, image `load`, `<details>`
toggle, Mermaid render and content size changes (`ResizeObserver`). Rebuilding it costs about
one layout: ~200 ms for a 1.6 MB HTML page, sub-millisecond when cached.

### Page → host (`window.wx.postMessage(JSON.stringify(msg))`)

| message | when |
|---|---|
| `{"type": "ready"}` | `preview.js` has run (once per shell load) — start calling the API |
| `{"type": "rendered", "chars": 1234}` | after every `setDocument`: the content's text length. Proof that a host → page call arrived (the self-test and Linux / macOS, where scripts bypass wx's `eval` wrapper, rely on it) |
| `{"type": "scroll", "line": 41.3}` | user scrolled (throttled: ≤ 1 per 50 ms, trailing edge included); not sent for scrolls caused by `scrollToLine` / `setDocument` |
| `{"type": "link", "href": "<absolute URL>", "raw": "<attribute>"}` | click on any link — HTML `<a>` / `<area>` and SVG `<a>` with `href` or `xlink:href` — except an in-page `#anchor` that exists (those scroll inside the page). `href` is resolved against `<base>`; `raw` is the attribute as rendered (markdown-it percent-encodes it). Pass either to `classify_link`. Navigation is always prevented; middle clicks are swallowed |
| `{"type": "toggle_task", "line": 12}` | click on a task checkbox, only with `RenderOptions(task_toggle=True)`; `line` = the list item's `data-line`. The click does not change the box — the host edits the source (`toggle_task(line_text)` gives the char index and new mark) and re-renders |
| `{"type": "error", "kind": "script", "message", "source", "line", "column"}` | `window.onerror` |
| `{"type": "error", "kind": "promise", "message"}` | unhandled rejection |
| `{"type": "error", "kind": "mermaid", "message"}` | Mermaid failed to load |
| `{"type": "error", "kind": "csp", "message", "directive", "blocked", "sample", "source", "line"}` | `securitypolicyviolation` — log at debug level |

Without `window.wx` (e.g. the shell opened in a browser for CSS work) messages go to
`console.log`.

The UI side must not echo either: when it scrolls the editor because of a `scroll` message,
it must not send that editor scroll back with `scrollToLine`.

## Content Security Policy

```
default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' file: data:; font-src 'self' file: data:; media-src 'self' file:;
base-uri 'self' file:; form-action 'none'
```

- `default-src 'none'` — no `connect-src` (fetch/XHR/WebSocket/EventSource), no frames,
  objects, workers, manifests. Nothing can reach the network.
- `script-src 'self'` — only our `preview.js` and the vendored Mermaid. No inline scripts and
  no inline event handlers; **no `'unsafe-eval'`: Mermaid 12.4 renders flowcharts and
  sequence diagrams without it** (measured: zero violations). With a `file:` page Chromium
  treats `'self'` as local files; `file:` works as well, `'self'` also survives a later switch
  to a virtual host mapping.
- `style-src 'unsafe-inline'` — required, measured by removing it: markdown-it emits
  `style="text-align:…"` on aligned table cells, Mermaid injects `<style>` elements and `style`
  attributes into its SVGs (≈100 violations and unstyled diagrams without it). Inline styles
  cannot fetch anything remote (`url()` falls under `img-src`/`font-src`).
- `img-src 'self' file: data:` — images next to the Markdown file anywhere on disk, and
  `data:` images. Remote images are not even emitted (placeholder), and a remote `<img>`
  created by script is blocked (verified). **CSP cannot say "host-less `file:`"**: `file:` is
  a scheme source, and a host source needs a host, so `file:` also admits
  `file://server/share/x` — on Windows an SMB connection that hands over the user's
  credentials, without a click. That is enforced by the page instead: `parseNodes` parses the
  HTML into an inert `<template>` and `sanitizeTree` resolves every resource URL with
  `new URL(value, base)` (entities already decoded, backslashes turned into slashes by the
  URL parser) and keeps only `data:` and `file:` with an empty host; `srcset` keeps all or
  nothing; `style` loses `url(…)` / `image-set(…)` / `@import` (any CSS escape drops the
  whole style); SVG `set` / `animate` and document-level elements are removed — all before
  anything is inserted. The pure parts (`resourceAllowed`, `srcsetAllowed`, `cleanStyle`)
  are tested under node (`tests/core/test_preview_js.py`).
- `base-uri 'self' file:` — `setDocument` sets `<base href>` to the document's folder.

Verified in a real WebView2 (Edge 158, wxPython 4.3.2) with a throwaway script: shell loads,
`ready` arrives, themes (dark/light) apply, local images (relative, with `%20`, raw `<img>`)
load after `<base>` changes, stylesheets stay applied, Pygments colours switch with the theme,
two diagrams render and an invalid one shows its error, a theme switch re-renders them,
`scrollToLine` ↔ `lineAtTop` round-trip within 0.02 lines, a same-document update replaces 1
block and keeps both the scroll position and the rendered SVG node, `scroll` / `link` /
`error` messages arrive, the task checkbox stays unchanged, `<script>` from Markdown does not
run, inline `onclick` does not run, `fetch("https://…")` fails with a `connect-src`
violation, every page under `docs/` renders without messages. `setDocument` of a 1.6 MB HTML
page through `RunScript` takes ~100 ms.

## UI side (`ui/preview.py`, `ui/editor/previews.py`, `ui/editor/preview_registry.py`)

Design: the preview belongs to the Markdown tab, not to a side pane. Since 0.4 the Markdown
preview is the first **preview provider** (Plugin API 1.2.0): the tab's split, the bar, the
commands and the per-tab memory are the editor's generic code (`PagePreview`, below), the
same for plugins' previews ([plugins → Preview providers](plugins.md#preview-providers-and-tab-toolbars-api-120)).
`MarkdownProvider` (key `markdown`, syntaxes `["markdown"]`, placement `side`, mode
`toggle`, default layout from `markdown.preview.layout`) is registered first in
`app.previews` (`PreviewRegistry`); its `MarkdownContent` is a thin adapter around the
unchanged `MarkdownPreview` widget — `shown()` → `ensure_built()` + `refresh()` +
`sync_scroll(force=True)`, `text_changed()` → `text_changed()` (its own debounce,
`markdown.preview.debounce_ms`), `scrolled()` → `sync_scroll()`, `focus()` → False (the
bar takes the focus). Links, task toggles, scroll sync and the shell are as before.

- `PagePreview` (`page.previews`, one per tab) chooses the tab's provider
  (`core/previews.choose_provider`: the remembered one, else built-in first, then by plugin
  name), builds the `PreviewBar` one dispatcher turn after the tab, and realises the tab's
  `PreviewState` (`core/previews.py`): `parts()` says whether editor / preview are visible;
  split → `SplitVertically` (`side`) or `SplitHorizontally` (`bottom`) at the remembered
  share (`sash`, a drag of the sash updates it; gravity = the share); tabs → the
  splitter's only window is the editor or the preview. The content (and its web view) is
  made the first time the preview is shown while the tab is not hidden by the notebook —
  else on the tab's first `EVT_SHOW`. After every `apply()` it compares `info()` (the
  plugin-visible layout, `core/previews.layout_info`) with what it reported last and calls
  the content's `layout_changed(info)` (API 1.3.0: `PreviewSession.layout_changed`);
  `plugin_show()` / `plugin_hide()` back a plugin's `PreviewProvider.show` / `hide`
  (never moving the focus).
- **Content conditions** (API 1.3.0): `PreviewProvider.conditional` / `accepts(page)`; the
  registry's `matching` / `choose` take the tab's `accept` (asked only for providers the
  selectors match). `PagePreview` keeps the answers until the text changes (`update()` →
  a recheck `CONTENT_DELAY_MS` after the last edit) or the file is saved, then `sync()`s.
- **Preview-only tabs** (API 1.3.0): `buffer.preview_only` = the provider key, decided by
  `PreviewRegistry.preview_only_for(path, root)` in `MainFrame.open_file` *before* reading
  (then `read_file_async(text=False)`: a stat only) or remembered by the session
  (`ViewState.preview_only`, lazy tabs). The editor stays empty, hidden and read-only;
  `PagePreview` shows the content alone (`only_parts()`), hides the bar, ignores the layout
  commands, and without the provider shows `_NoPreview` (*Open as Text* →
  `MainFrame.reopen_as_text`). `save_view` writes nothing; a disk change or *Reload* calls
  `PagePreview.file_changed()` instead of reading the file; no LSP / git / debug attach.
- Commands (`ui/commands/view_cmds.py`): `view.toggle_preview` (Ctrl+K, Ctrl+V),
  `view.toggle_preview_layout` (Ctrl+K, Ctrl+Shift+V), `view.toggle_preview_panel`
  (Ctrl+K, Ctrl+Alt+V: collapses an `always` preview; elsewhere = toggle preview),
  `view.choose_preview`. The 0.3 ids `markdown.toggle_preview` /
  `markdown.toggle_side_by_side` stay as aliases (no palette title).
- Memory: the tab's state goes into the session (`ViewState.preview`,
  [sessions](sessions.md)); `apply_view_state` hands it back to `page.previews.restore()`.
  A layout the user never chose stays `null`, so `markdown.preview.layout` still decides.
- Old entry points stay for callers that only know Markdown: `page.show_markdown()`,
  `toggle_markdown()`, `toggle_markdown_layout()`, `current_layout()`, `md_bar`,
  `md_shown`, `md_layout`, `preview` (the `MarkdownPreview` once shown),
  `MarkdownBar` (= `PreviewBar`).

What every web surface needs — the backend choice, `webview_available()` /
`missing_webview_text()`, the WebView2 data folder, `add_script_handler` (with the lifetime
fix) and `run_script` — lives in `ui/webview/` ([web views](webviews.md)), shared with the
terminal and plugin pages; `ui/preview.py` re-exports those names. The preview keeps its own
`file:` shell (plugin pages are served differently: a URL scheme per plugin, ES modules).

- `EditorPage` keeps the editor in a `wx.SplitterWindow` (`view.page` points back to the
  page — the view's parent is the splitter). Tabs with a provider get a `PreviewBar`:
  owner-drawn **Edit | Preview** tabs hanging from the editor + a *Side by side* button
  (an `always` provider: its title + *Hide* / *Show*).
- `MarkdownPreview` (one per Markdown tab) creates its WebView on first show, loads the
  shell once and drives it with **`RunScriptAsync`** only — a synchronous `RunScript`
  called while handling a WebView message (or inside a secondary event loop such as the
  tests' `pump`) waits forever for its result.
- When the preview is shown the keyboard focus goes to the bottom tabs, not into the
  WebView (another process: our key hook wouldn't see Ctrl+K, Ctrl+V there).
- Links to other `.md` files → `MainFrame.open_markdown(path, preview=True, fragment)`
  (a tab on Preview); Help → Documentation uses the same. Other files → `open_file`;
  folders → `settle_directory` in the executor, then `preview.open_folder` (the file
  manager; macOS: `open -R`, since `open` launches an `.app` bundle) only for a real
  folder. Before any of these, a network target (`network_prompt`) →
  `confirm_network_target` (both module-level, tests replace them).
- WebView2's profile lives in `<data>/webview2` (`WEBVIEW2_USER_DATA_FOLDER`, set before the
  first WebView) instead of `%LOCALAPPDATA%\<exe name>`.
- Headings feed the Outline pane / Goto `@` (`core/markdown/outline.py`).
- Tests: `tests/ui/test_preview.py` (a real web view on every platform; skipped without
  one) read page state through the page's message channel, as the app does: `_js(preview,
  expr)` runs a script with `MarkdownPreview.run_script` that posts `String(expr)` with
  `window.wx.postMessage` (type `u3k_test_result`, which the preview ignores) and waits for
  it as `EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED` — not `RunScriptAsync` +
  `EVT_WEBVIEW_SCRIPT_RESULT`, whose `eval()` wrapper the page's CSP refuses in WebKitGTK and
  WKWebView. The CSP stays as it is.

## Testing

`tests/core/test_markdown.py` (rendering, line map, slugs, docs anchors, Pygments, Mermaid,
safety filter, CSP, links, speed) and `tests/core/test_preview_js.py` (runs the pure
interpolation helpers of `preview.js` under node; skipped if `node` is missing). The page
itself is checked by the UI's smoke tests and the manual click test.
