# The diff view (0.6.0)

> **Status: architect's spec (draft).** It fixes the shapes the workers build against: the
> `DiffDocument` model (W1), the page <-> host JSON protocol (W2 / W3 / W4), the commands,
> settings and theme keys. Workers turn the sections into the final developer guide as they
> land their parts; changes to a fixed shape go through the architect first.

One component shows every diff of the editor the way GitHub / GitLab do: the working
changes of a file (index <-> worktree, HEAD <-> index), a commit, a branch compare, and a
pull / merge request's file with its review threads. It replaces the text `diff` tabs; the
text form stays as **Diff as Text** and as the fallback without a web view engine.

## Layers

| Module | Thread | What |
|---|---|---|
| `core/diffdoc.py` (W1) | any | `DiffDocument`: the whole file as rows (context / added / removed in place, old + new numbers, hunk ids), split pairing, gaps, thread anchoring, `to_wire()`. Pure, no wx. |
| `core/intraline.py` (W1) | any | Word / character changes inside a pair of changed lines. Pure. |
| `data/webview/diff/` (W2) | page | `index.html`, `diff.js`, `diff.css`: virtualised rendering (unified / split), selection, gutter `+`, comment blocks, composer, review bar. Plain JS, no build step, no network, CSP of `core.webview.build_csp`. |
| `ui/diffview/` (W3) | GUI | `DiffTab` (a page of `frame.notebook`, like `DocsPage`), sources, syntax style runs, stage / unstage / discard, commands, keys, refresh. |
| `ui/diffview/review.py` + `services/forge/*` (W4) | GUI / async | Threads, replies, resolve, suggestions + apply, new comments, pending review, viewed. |

The page is served like a plugin page: `ui.webview.page.WebPage` with
`root = package_data_dir() / "webview" / "diff"`, `entry = "index.html"`, label `diff`
(`core.webview.host_label`) — so it gets the `u3k.js` bridge, the CSP, theme variables and the
keyboard hand-back for free. All diff traffic is `u3k.post(msg)` (page -> host, envelope type
`message`) and `WebPage.send(json)` -> `u3k.onMessage` (host -> page).

## `DiffDocument` (W1, `core/diffdoc.py`)

```python
type RowKind = Literal[" ", "+", "-", "gap"]

@dataclass(frozen=True, slots=True)
class Row:
    kind: RowKind
    old: int | None          # 1-based old line number (None for "+" and "gap")
    new: int | None          # 1-based new line number (None for "-" and "gap")
    text: str                # decoded line, no EOL ("" for "gap")
    hunk: int | None = None  # index into DiffDocument.hunks (None: outside every hunk)
    index: int | None = None # index into the source FileDiff.hunks[hunk].lines (staging)
    no_eol: bool = False     # the line has no newline at the end of its side
    eol_changed: bool = False  # "-"/"+" pair that differs only in "\r" (shown as a marker)
    gap: int = 0             # "gap": number of lines not available (old side count)
    gap_new: int = 0         # "gap": new side count

@dataclass(frozen=True, slots=True)
class DocHunk:
    first: int               # first row (inclusive)
    last: int                # last row (inclusive) — the hunk's own lines, not context around it
    header: str              # "@@ -a,b +c,d @@ section"
    source: int | None       # index into the FileDiff's hunks (None: computed, not stageable)

@dataclass(frozen=True, slots=True)
class DiffDocument:
    rows: tuple[Row, ...]
    hunks: tuple[DocHunk, ...]
    split: tuple[tuple[int, int], ...]   # (left row | -1, right row | -1) per split line
    complete: bool                       # False: has "gap" rows (texts missing / too big)
                                         # or the end is unknown (both texts missing)

    def row_of(self, side: Literal["old", "new"], line: int) -> int | None: ...
    def change_rows(self) -> list[int]: ...       # first row of each change block (next / prev)
    def lines_in(self, rows: Iterable[int]) -> dict[int, frozenset[int]]: ...
        # rows -> {source hunk: line indices} for core.gitdiff.build_patch (only +/- rows of
        # stageable hunks; context rows are ignored)
    def to_wire(self, styles: Mapping[int, StyleRuns] | None = None, *,
                word_diff: bool = True) -> dict: ...   # see "Wire form"

@dataclass(frozen=True, slots=True)
class Anchor:
    row: int                 # row of the (last) line
    start_row: int | None = None  # first row of a range (None: single line)
```

**Builders**

- `from_hunks(old_text: str | None, new_text: str | None, fd: FileDiff, *, max_lines=...)`
  — git's (or the host's) hunks laid over the whole file. Lines outside the hunks are context
  rows with both numbers (numbers advance by the hunks' size changes). **Validation**: every
  context / removed line of a hunk must equal the old text at its number, every context /
  added line the new text; a mismatch (or a missing text, or more than `max_lines` on a side)
  falls back to **hunks only**: the hunks' rows with `gap` rows between / around them. Row
  `hunk` / `index` point into `fd.hunks` so selections map straight to `build_patch`.
- `from_texts(old_text, new_text, *, ignore_whitespace=False, context=None)` — computed with
  `core.line_changes.diff_blocks` (whitespace ignored = blocks over lines with all whitespace
  runs removed; the rows still show the real text). Hunks get `source=None` (not stageable).
  Used for *Ignore whitespace* on every source, for untracked / added files, and for
  sources without git hunks.
- Line splitting follows `core.line_changes.split_lines` (`\n`, `\r\n`, lone `\r` like the
  editor); `text` never carries the EOL. A `-`/`+` pair whose texts differ only in a trailing
  `\r` gets `eol_changed` (the page shows "line ending changed").

**Split pairing**: inside each change block (a run of `-` then `+` rows), removed `i` pairs
with added `i`; the longer side's rest pairs with `-1` (a filler on the other side). Context
rows pair with themselves `(r, r)`. Gap rows `(r, r)`.

**Intraline** (`core/intraline.py`): `changes(a: str, b: str) -> tuple[list[Span], list[Span]]`
for each split pair (also used in unified view). Tokens = identifier runs, number runs, single
punctuation chars, whitespace runs; diff the token lists (`difflib.SequenceMatcher`,
`autojunk=False`), then merge spans separated by ≤ 1 equal whitespace token. When the equal
part is under 40 % of the longer line, return no spans (the whole line is the change —
highlighting everything is noise). Lines over 1000 chars: no spans. **Offsets are UTF-16
code units** (JS string indices) — `Span = (start, length)`.

**Threads** (pure part): `anchor(doc, side, line, start_side=None, start_line=None) -> Anchor
| None` — the row of the last line (+ first row of a range), None when the line is not in
the document (gap / outside). Deciding *whether* an outdated thread still belongs there is
the forge layer's job (W4, as `services/forge/patch.py` does today).

**As built (W1)** — details the shapes above leave open:

- `from_hunks`, `from_texts` and `anchor` are **module-level functions** of
  `core/diffdoc.py` (not class methods). `from_hunks(old_text, new_text, fd, *,
  max_lines=MAX_LINES (50 000), encoding="utf-8")`: `encoding` decodes the hunk lines
  (bytes) and must be the encoding the host decoded the texts with — otherwise they do not
  match and the document is hunks only. A `FileDiff` binary → an empty document.
- **None texts**: in `from_hunks` a side that does not exist in the `FileDiff` (added file:
  old side; deleted file: new side) may be None = empty text; a None for an existing side
  is "missing" → hunks only. In `from_texts` None is always the empty text.
- **Validation** covers more than the hunk lines: the lines between / after the hunks must
  be equal on both sides (old line k = new line k + offset), the remaining line counts after
  the last hunk must agree, and the final-newline state must match (`\ No newline` markers
  vs the texts).
- **Hunks only**: the trailing gap's size comes from whichever text is known (outside the
  hunks both sides have the same number of lines); with both texts missing there is **no
  trailing gap** (its size is unknown) and `complete` is False. A hunks-only document whose
  hunks cover the whole file has no gap rows and is `complete`.
- `Row.hunk` is the index into `DiffDocument.hunks`; a source hunk without lines (malformed)
  gets no `DocHunk`, so use `DocHunk.source` (not `Row.hunk`) for `fd.hunks`.
  `lines_in` returns `{source hunk: frozenset(line indices)}`, sorted, skipping context /
  gap rows, rows of computed hunks and out-of-range rows.
- **Change block** (split pairing, `change_rows`, `eol_changed`, word spans): a maximal run
  of `-`/`+` rows of the same doc hunk, whatever their order; the i-th `-` pairs with the
  i-th `+`.
- `from_texts`: lines are compared with their line-ending kind (CRLF ≠ LF) and the missing
  final newline, like git; with `ignore_whitespace` every whitespace run (incl. the `\r`)
  is removed, so EOL-only changes disappear. Equal rows show the **new** side's text.
  Hunks are formed like git's: `context` lines around each change, changes at most
  `2 * context` lines apart share a hunk; `context=None` shows the whole file and uses 3
  for the hunk ranges; with a `context`, the rest becomes gap rows. Headers `@@ -a,b +c,d @@`
  (no section), `source=None`.
- `anchor`: a range start that is not in the document or lies after the end row is
  dropped (`start_row=None`); `start_side` defaults to `side`.
- `to_wire`: word spans for each split pair of a `-` and a `+` row (not for `eol_changed`
  pairs); `styles` runs are copied as given (`[start, length, style]`, UTF-16).
- **Style runs helper** (for W3): `core/textoffsets.py` — `runs_from_styles(styles)`
  collapses a line's per-byte style numbers into `(byte_start, byte_len, style)` runs;
  `utf8_runs_to_utf16(text, runs)` converts them to UTF-16 `(start, length, style)` for the
  line's `str` (offsets inside a character round down to its start; empty runs dropped).
- Bench: `uv run python bench/diffdoc.py` (5 000 / 50 000 lines). 5 000 lines with a change
  every 50 lines: `from_hunks` ≈ 8 ms, `from_texts` ≈ 10 ms, `to_wire` with word spans
  ≈ 4 ms, 0.52 MB of JSON.
- Page contract: `tests/ui/diffview/test_wire_model.py` (no GUI) runs `to_wire()` of
  documents from every builder through the page's wire-shape check (`test_page_files.py`)
  and, under node, through `model.js` (split pairing, layout, code HTML with UTF-16 spans).
  That check measures span ends in UTF-16 units and accepts `complete: false` without gap
  rows (hunks only, end unknown).

### Wire form (`to_wire`)

Compact, one JSON object; rows are arrays to keep a 5000-line file around 1 MB:

```jsonc
{
  "rows": [
    // [kind, old, new, hunk, flags, text, styleRuns, wordSpans]
    //  kind: " " | "+" | "-" | "gap"; old/new/hunk: int | null
    //  flags: bit 1 no_eol, bit 2 eol_changed
    //  styleRuns: [[start, length, style], ...]  (UTF-16 offsets, style = index into "styles")
    //  wordSpans: [[start, length], ...]         (intraline, UTF-16)
    //  gap rows: ["gap", null, null, null, 0, "", [oldCount, newCount], []]
    [" ", 1, 1, null, 0, "import os", [[0, 6, 5], [6, 3, 0]], []]
  ],
  "hunks": [{"first": 10, "last": 14, "header": "@@ -8,5 +8,6 @@ def f():", "stage": true}],
  "split": [[0, 0], [1, 1], [2, -1], [3, 4]],
  "complete": true
}
```

## Syntax colours (W3, `ui/diffview/styles.py`)

One hidden `stc.StyledTextCtrl` per frame, configured like an editor view of the file's
syntax (the editor's own lexer + theme code — no second highlighter). For each side: `SetText`,
`Colourise(0, -1)`, `GetStyledText` → per-line runs of equal style, converted from UTF-8
bytes to UTF-16 offsets. Removed rows use the old text's runs, the others the new text's.
`styles` = for every style number used: `{"fg", "bg", "bold", "italic", "underline"}`
(`bg` only when it differs from the default background). Lines over 2000 chars and files
over `diff.max_lines` get no runs. Runs on the GUI thread, in slices (≤ 8 ms each, via the
`Dispatcher`) for big files; the doc is sent first without runs only if that takes longer
than 150 ms (then a `styles` message follows).

## Page <-> host protocol

Every message is an object with `op`. Host -> page: `WebPage.send(encode_json(msg))`.
Page -> host: `u3k.post(msg)`. Requests from the page that change something carry `req`
(an integer the page picks); the host always answers `{"op": "result", "req", "ok",
"error"?}` so the page can keep a composer's text after a failure. Unknown ops are ignored
(logged once) on both sides — new ops are additive.

### Host -> page

| op | Fields | Meaning |
|---|---|---|
| `init` | `title`, `source` `{kind, label, detail}`, `file` `{path, oldPath, status, binary, mode?, similarity?, oldSize?, newSize?, tabSize, language}`, `layout` (`"unified"`/`"split"`), `ignoreWhitespace`, `wordDiff`, `caps`, `doc` (wire form), `styles`, `threads`, `orphans`, `review`, `viewed`, `keepPosition` | Everything the page shows. Sent after `ready` and on every refresh; `keepPosition: true` keeps the scroll anchor (top row's old/new number) and the cursor row (also the selection and the open composers whose lines are still there; a draft whose lines are gone is dropped with a notice). `oldSize` / `newSize` (bytes, optional): shown for a binary file. |
| `styles` | `styles`, `runs` (`[[row, styleRuns], ...]`) | Syntax runs that arrived after `init`. |
| `threads` | `threads`, `orphans` | Review threads again (after a reply / resolve / reload) — rows unchanged. |
| `review` | `review` | Pending review state changed. |
| `viewed` | `viewed` | |
| `layout` | `layout` | From `diff.toggle_layout`. |
| `nav` | `what`: `change`/`comment`/`hunk`, `dir`: 1 / -1 | From the commands (Alt+F5 …); the page moves its cursor row and scrolls it to the centre; answers `{"op": "status", "text"}` ("Change 3 of 7", "No more comments"). |
| `reveal` | `side`, `line` | Scroll to a line (opened from a thread in the review pane, from the editor): the cursor goes there, centred. Not in the doc → `{"op": "status", "text": "Line N is not in this diff"}`. |
| `rendered` | `req`, `html` | Answer to `render` (composer preview). |
| `result` | `req`, `ok`, `error` | Answer to a request. |
| `busy` | `text` / null | A long operation (stage, submit) — the page dims the affected actions. |

`caps` (what the page offers): `{"stage", "unstage", "discard", "lines"` (line-level
staging; false with Ignore whitespace / computed hunks), `"comment"`, `"commentOutsideHunks"`
(GitLab true, GitHub false), `"rangeAcrossHunks"` (false on both), `"suggest"`, `"review"`,
`"resolve"`, `"viewed"`, `"applySuggestion"`, `"openInEditor"}`.

`threads` items:

```jsonc
{
  "id": "PRRT_…", "row": 41, "startRow": 39,      // rows in doc; null: not shown in this diff
  "side": "new", "line": 42, "startLine": 40,
  "outdated": false, "resolved": false, "collapsed": false,   // resolved ones start collapsed
  "canReply": true, "canResolve": true,
  "comments": [{
    "id": "PRRC_…", "author": "alice", "time": "2026-12-01T09:30:00Z", "edited": false,
    "html": "<p>…</p>",                    // host-rendered Markdown, raw HTML escaped
    "body": "…",                           // optional: the Markdown source (Edit starts from it;
                                           // without it Edit starts from the html's text)
    "pending": false, "canEdit": true, "canDelete": true,
    "suggestions": [{"index": 0, "old": ["a = 1"], "new": ["a = 2"], "canApply": true}]
  }]
}
```

`orphans`: threads with `row: null` (outdated beyond this diff, file-level, other version) —
shown in a block above the first row with their original excerpt (`excerpt`: diff text) and
*Open in Review Pane*.

`review`: `null` (no review possible) or `{"pending": bool, "count": int, "verdicts":
["comment", "approve", "request_changes"], "provider": "github"|"gitlab"}`.

`viewed`: `null` (not a change request) or `{"value": "viewed"|"unviewed"|"changed",
"local": bool}` (`changed` = GitHub's DISMISSED: viewed, then changed).

### Page -> host

| op | Fields | Host does |
|---|---|---|
| `open` | `side`, `line`, `column` | Double-click on a row / `Enter`: the file in the editor at that line (`new` side; an `old`-side line maps through the doc to the nearest new line). Old version of a deleted file: read-only text tab. `column`: 0-based, UTF-16 code units into the row's text (0 from the keyboard). |
| `stage` / `unstage` / `discard` | `req`, `hunk` (doc hunk) or `rows` (every row index of the selection, ascending) or `file: true` (the whole file: the header's buttons — binary, renamed, untracked files) | `DiffDocument.lines_in(rows)` / the hunk's `source` → `core.gitdiff.build_patch` → `GitRepo.apply` (the semantics of `ui/git/bridge.py apply_selection`); `discard` asks first (`git.confirm_discard`). Then a refresh `init` with `keepPosition`. |
| `layout` | `layout` | Remember it (`diff.layout` is the default; the tab keeps its own). |
| `ignoreWhitespace` | `value` | Rebuild with `from_texts(ignore_whitespace=True)` / back. |
| `comment` | `req`, `startRow`, `endRow`, `body`, `mode`: `single`/`review` | New thread (W4: rows → `DiffPosition`, `RangeError` codes as text). `mode: review` comes from *Start a review* (no pending review yet: the host starts one) and *Add review comment*. |
| `reply` | `req`, `thread`, `body`, `mode` | |
| `resolve` | `req`, `thread`, `value` | |
| `edit` / `delete` | `req`, `comment`, `body`? | Delete asks first. |
| `applySuggestion` | `req`, `thread`, `comment`, `index` | Decision (2): PR branch checked out → `LineEdit` into the editor buffer (one undo step); else confirm, then commit through the host's API. |
| `review` | `req`, `action`: `start`/`submit`/`discard`, `verdict`?, `body`? | |
| `viewed` | `req`, `value` (bool) | GitHub: `markFileAsViewed` / `unmarkFileAsViewed`; GitLab: local. |
| `render` | `req`, `body` | Markdown → `rendered` (composer preview). |
| `cursor` | `row` | The cursor row (for commands that act "at the cursor", the status bar). |
| `selection` | `rows` (`[first, last]` or null) | For `diff.stage_selection` & co. from the keyboard / menu. |
| `menu` | `row`, `x`, `y` | Right click: the host shows a native context menu (stage / discard / comment / copy / open). A row outside the selection becomes the cursor first (`cursor` / `selection` are sent before `menu`). `x`, `y`: CSS pixels from the page's top left corner. |
| `copy` | `text` | Copy (the page builds the text without the gutter / markers). The page also puts the text on the clipboard event itself; the host writes it to the clipboard (the same text — harmless when both happen). The selection bar's *Copy* sends only this message. |
| `link` | `url` | A link in a comment (the WebPage navigation rules apply anyway). |
| `status` | `text` | The answer to `nav` / a failed `reveal`, and the page's own `[` `]` `n` `p` keys ("Change 3 of 7", "No more comments", "No changes"): the status bar. |
| `openThread` | `thread` | *Open in Review Pane* of an orphan thread: the review pane shows that thread. |

## The page (W2)

Files (`src/untitled3000/data/webview/diff/`, plain JS, no build step, classic scripts):

```
index.html   the static skeleton: top bar (file, +/- counts, Ignore whitespace, Unified /
             Split, file actions, Viewed), review bar, the scroll area (#head, #vbox),
             the horizontal scroll bars, the toast; <style id="syntax"> for the .sN rules
model.js     pure helpers, no DOM (window.DiffModel; node tests: tests/ui/diffview/
             test_model_js.py): esc, codeHtml (style runs + word spans), cols, Layout
             (unified / split lines <-> rows), rowOfNumber, Heights (chunk index),
             changeStarts / navIndex, commentable / commentRange, suggestionLines,
             linesText, relTime, styleSheet
diff.js      the page: messages, virtualisation, rendering, mouse / keyboard, composers,
             review bar; window.diffview.stats() for tests and debugging
diff.css     layout and colours (CSS variables only, see Theme keys)
```

- **Lines**: unified = one line per row; split = one line per `doc.split` pair (the page
  pairs the rows itself, like `core/diffdoc.py`, when `split` is missing or invalid). A
  line has a fixed height (`--row-h`, measured from the mono font: 1.25 × the text height),
  **no wrapping**. Gutters: old number, new number, the `+` comment button, the marker (`+`
  / `-` / `~` for eol_changed) in unified; number, `+`, marker per side in split. Notes
  after the text: "line ending changed" (flag 2), "no newline" (flag 1). A line over 20 000
  characters is cut in the DOM (`…`, the count in its title).
- **Horizontal scrolling**: the code cells clip (`overflow: hidden`) and their text is
  moved by `--sx-u` (unified) / `--sx-l` / `--sx-r` (split sides); one scroll bar per code
  column below the scroll area, sized from the widest line of that side (`cols` × the
  character width). Shift + wheel / a horizontal wheel over a side scrolls that side.
  Vertical scrolling is shared.
- **Virtualisation**: lines in chunks of 100; a chunk = its lines + the blocks attached to
  them (hunk bars *before* a hunk's first line; threads, then new-comment composers
  *after* their line), in normal flow, absolutely positioned at its offset from
  `DiffModel.Heights` (prefix sums; a chunk's height is estimated — lines × `--row-h` +
  block estimates — until rendered, then measured, re-measured by a `ResizeObserver`).
  Only the chunks within the viewport ± one screen are in the DOM (≈ 100–300 lines). A
  height change above the view keeps the view's top chunk where it was. A block change
  (thread, composer, review state) re-renders only the chunks whose block signature
  changed. The scroll handler updates on the next animation frame or after 60 ms,
  whichever comes first (an occluded web view may not run frames). Headless Edge: 5000 and
  50 000 rows both keep ~100 lines in the DOM; 50 000 rows ≈ 1 M px of height.
- **Text**: built as escaped HTML strings (`DiffModel.esc` / `codeHtml`), style runs →
  `<span class="sN">`, word spans → class `w` (a segment inside both gets `class="sN w"`,
  adjacent equal segments merge), `tab-size` from `file.tabSize`. `innerHTML` is only set
  from strings the page built (the chunks, `#head`, the selection bar); the only host HTML
  inside them is a comment's `html` and the `rendered` preview. Style rules are generated
  from `styles` and accept only `#hex` / `rgb()` / `rgba()` colours.
- **Cursor and selection**: a click in the code column = cursor (`cursor`; in split the
  row of the clicked side); a click in the gutter selects that line, Shift+click / a
  gutter drag extends it (`selection`). In split the selection belongs to the side it
  started on: `rows` are that side's rows (fillers skipped), so a selection on the old side
  of a change pair never includes the new side's rows. With a selection a floating bar
  shows *Comment* (when the range can be commented), *Stage / Unstage / Discard lines*
  (with `caps.lines` and a change row of a stageable hunk in it) and *Copy*. Text
  selection in the code column is native; in split it stays on one side (the other side
  is made unselectable on mouse down). Ctrl+C: the selected code text without gutters /
  notes, else the selected rows' text.
- **Comment ranges**: `+` appears on hover where a row can be commented (`caps.comment`;
  inside a hunk unless `commentOutsideHunks`); a drag on `+` extends over commentable
  lines of the same side, stopping at a hunk boundary unless `rangeAcrossHunks`.
- **Keyboard** (when the page has focus, not in a text field): Up / Down / PgUp / PgDn /
  Home / End move the cursor; Shift extends the selection; `Enter` = `open`; `Escape`
  clears the selection; `c` = comment on the selection (else the cursor line); `s` / `u` /
  `x` = stage / unstage / discard the selection, without one the hunk at the cursor (the
  host asks before discarding); `[` `]` prev / next change, `n` / `p` next / prev comment
  (answered with `status` like `nav`); `v` toggles Viewed. Keys the page does not handle
  go back to the editor (`u3k.js` hand-back).
- **Comments**: thread blocks after their last line (`row`, on `side` in split): outdated /
  resolved badges, `Line N` / `Lines A–B` (+ "(old)"), per comment the author, the
  relative time (absolute in `title`), `edited`, a *Pending* badge, the host's HTML,
  suggestions as `-` / `+` lines with **Apply** (`canApply` and `caps.applySuggestion`),
  *Edit* / *Delete* (`canEdit` / `canDelete`), *Reply…* (`canReply`), *Resolve /
  Unresolve conversation* (`canResolve` and `caps.resolve`). Collapsed threads
  (`collapsed`; the user's toggle wins until the next `init`) show only the head with the
  first author. Links in comment HTML → `link`. Orphans: a block at the top with each
  thread's `excerpt` and *Open in Review Pane* (`openThread`).
- **Composers** (a new comment under its last line; reply / edit inside the thread):
  *Write* / *Preview* (`render` → `rendered`), *Insert suggestion* (new side only: a
  suggestion block with the range's context + added lines; for a reply the thread's
  lines), *Cancel*, and: new comment → *Add single comment* (primary) + *Start a review*
  (`caps.review` and a `review` object); with a pending review → *Add single comment* +
  *Add review comment* (primary); reply → *Reply* (or the pending pair); edit → *Update
  comment*. Ctrl+Enter = the primary button. While a request runs its buttons are
  disabled; `result` with `ok: false` keeps the text and shows the error under it; `ok`
  closes the composer. An empty body is not sent.
- **Top bars**: status badge, path (`oldPath → path` when renamed), source label,
  similarity / mode, +N −M counts, *Ignore whitespace* (`ignoreWhitespace`), the layout
  switch (`layout`; a host `layout` is not echoed), *Stage / Unstage / Discard file* per
  `caps` (`file: true`), *Viewed* (a `viewed` request, shown at once, reverted on
  failure; "changed" = unchecked with a hint). The review bar (only with `review`): the
  pending count, *Submit review…* / *Review changes…* (a panel: body, the verdicts of
  `review.verdicts` → `review` `submit`), *Discard review* (`review` `discard`). `busy`
  shows its text and dims every action button. A failed request without a composer shows
  a toast for 6 s.
- **Head notices**: "Binary file (sizes)", "No changes" (no rows), "Only the changed parts
  are shown…" (`complete: false`).
- **State**: `u3k.setState` is not used (the host owns restore) — the page reports
  `cursor`; on `init` with `keepPosition` it keeps its own position by line numbers.

## Host (W3, `ui/diffview/`)

- `DiffTab(wx.Panel)`: holds the `WebPage`, the source, the current `DiffDocument` and
  `FileDiff`, the layout, ignore-whitespace flag; title **`DIFF: <name>`** (+ `(staged)`,
  `(#12)` / `(!12)`, `(abc1234)`, `(main…feature)`); tooltip = source + path. One tab per
  (source, path): opening it again focuses and refreshes it. Not restored with the session
  in 0.6.0 (closed on exit) — *open question for later*.
- **Sources** (`sources.py`, async, `AsyncRuntime`): each yields `(old_text | None, new_text
  | None, FileDiff | None, caps)`:
  - `WorkingChanges(repo, path)` — index ↔ worktree (`git show :path`, the file on disk,
    `repo.diff(path)`); stage / discard.
  - `StagedChanges(repo, path)` — HEAD ↔ index; unstage.
  - `Untracked(repo, path)` — empty ↔ file (`from_texts`); stage = `git add` the file.
  - `CommitFile(repo, sha, path)` — `sha^` ↔ `sha` (root commit: empty old side); read-only.
  - `Compare(repo, base, head, path)` — `merge-base(base, head)` ↔ `head` (three-dot like
    GitHub); read-only.
  - `ChangeRequestFile(fs, cr, file)` (W4) — old text at the merge base (GitHub: `git
    merge-base base_sha head_sha`; GitLab: `diff_refs.base_sha`), new text at `head_sha`,
    hunks from `ChangedFile.patch`; missing commits → hunks-only document + a *Fetch* action.
- **Refresh**: git sources follow the repo state (`RepoState` change events, saves of the
  file) — debounced 300 ms, `init` with `keepPosition`. The file deleted / no longer changed
  → the page shows "No changes" (the tab stays until closed).
- **Entry points**: `git.diff_file` / `git.diff_file_staged` (ids kept) open the DiffTab;
  the Git pane's double-click on a file; blame → *Show Commit Diff of This Line*; the review
  pane's file list (W4). With `diff.web_view: false` or without a web view engine they open
  the text tabs as before.
- **Double-click → editor**: `frame.open_file(path, then=goto line)`.

## Commands, keys, settings, context, theme

Commands (`area.verb_object`, titles under **Diff:**): `diff.toggle_layout`,
`diff.toggle_ignore_whitespace`, `diff.next_change`, `diff.prev_change`, `diff.next_comment`,
`diff.prev_comment`, `diff.stage_selection`, `diff.unstage_selection`,
`diff.discard_selection`, `diff.comment_selection`, `diff.open_in_editor`, `diff.as_text`
(the current diff as a text tab — today's view), `diff.refresh`, `diff.toggle_viewed`,
`diff.compare_with_branch` (file vs a branch, picker), `diff.show_commit_file` (blame line's
commit). `git.diff_file`, `git.diff_file_staged` keep their ids and open a DiffTab.

Keys (`default_keymap.jsonc`, `when: "diff_focus"`): Alt+F5 / Alt+Shift+F5 next / prev
change, Ctrl+K Ctrl+S / Ctrl+K Ctrl+Shift+S / Ctrl+K Ctrl+Z stage / unstage / discard
selection (the hunk at the cursor without a selection), F12 open in editor, Ctrl+Alt+N /
Ctrl+Alt+Shift+N next / prev comment. The page's own single-letter keys are page-local.

Context key (`ui/context_keys.py`): `diff_focus` — a diff tab's page has the keyboard focus.

Settings (`default_settings.jsonc`, with `// description`):
`diff.web_view` (true), `diff.layout` (`"unified"`), `diff.ignore_whitespace` (false),
`diff.word_diff` (true), `diff.max_lines` (50000 — per side; beyond: hunks only).

Theme keys (both bundled themes; fallbacks derived from `git_added` / `git_deleted` at
15 % / 35 % alpha over `background` when a theme lacks them): `diff_added_background`,
`diff_removed_background`, `diff_added_word`, `diff_removed_word`, `diff_filler`,
`diff_hunk_background`. Sent to the page as `--diff-*` variables next to the `--u3k-*` ones.

| Theme key | CSS variable (the exact name the page reads) | Used for |
|---|---|---|
| `diff_added_background` | `--diff-added-bg` | added rows / the new side of a change, suggestion `+` lines |
| `diff_removed_background` | `--diff-removed-bg` | removed rows / the old side |
| `diff_added_word` | `--diff-added-word` | intraline word spans on added rows |
| `diff_removed_word` | `--diff-removed-word` | intraline word spans on removed rows |
| `diff_filler` | `--diff-filler` | the empty side of a split pair |
| `diff_hunk_background` | `--diff-hunk-bg` | hunk bars, gap rows |
| — (optional) | `--diff-added-gutter`, `--diff-removed-gutter` | number / marker columns of changed rows |
| — (optional) | `--diff-selection` | the row selection overlay (translucent) |

Every variable is optional for the page: without it `diff.css` derives the colour from the
`--u3k-*` ones with `color-mix()` (`--u3k-success` / `--u3k-error` at 15 % / 40 % / 25 %
over `--u3k-bg`, `--u3k-accent` at 10 % for hunks, 22 % for the selection) and, on engines
without `color-mix()`, uses fixed translucent rgba values.

## Fallbacks and limits

- No web view engine / `diff.web_view: false`: text tabs (today's `open_diff` /
  `show_patch` with `PatchTab` comments).
- Binary: the page shows "Binary file" (+ sizes); stage / unstage / discard the whole file.
- Rename / copy / mode change: a header line; hunk / line staging off for those files (as
  today, `core/gitdiff` patches carry no rename info) — whole-file actions only.
- Over `diff.max_lines`: hunks only (gap rows) — still stageable, commentable.

## Tests

- W1: `tests/core/test_diffdoc.py`, `tests/core/test_intraline.py` (whole file, hunks-only
  fallback on mismatch, gaps, no-EOL, CRLF, eol-only change, split pairing, `lines_in` →
  `build_patch` round trip applied with real git in a temp repo, UTF-16 offsets with
  astral characters, ignore whitespace).
- W2: `tests/ui/diffview/`: `docs.py` builds `init` messages from two texts (difflib,
  independent of `core/diffdoc.py`); `fixtures/*.json` are its output for manual checks
  (small file, PR with threads / suggestions / orphans, hunks only), `big_init(n)` makes
  5000 / 50 000 rows. Non-GUI: `test_model_js.py` (model.js under node),
  `test_page_files.py` (local assets only, no inline scripts / eval / network, the
  `innerHTML` sinks, the fixtures' wire shape). GUI (`-m gui`, CI) `test_diff_page.py`: a
  real `WebPage` fed with `send`: render, escaping, the virtualised row count while
  scrolling (5000 and 50 000 rows), first paint within budget (generous on CI), layout
  toggle, gutter selection → `selection`, stage keys / buttons, `open` / `menu`, `nav` /
  `reveal` → `status`, threads / orphans / review bar / Viewed, the composer (`render`,
  `comment` with `req`, text kept on failure), reply with a suggestion, edit,
  `keepPosition`, copy, `styles`, gap rows.
- W3: non-GUI tests for sources (temp git repos), styles conversion (UTF-8 → UTF-16 runs,
  pure part in `core`), commands registered + documented; GUI tests for the tab (CI).
- W4: fake forge (`services/forge/fake.py`) end to end: threads placed, reply / resolve /
  suggestion apply (local + API path), review submit, viewed (GitHub GraphQL, GitLab local).
