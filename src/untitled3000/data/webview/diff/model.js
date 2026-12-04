/*
 * Untitled 3000 — the diff view's pure helpers (no DOM): escaping, a row's code HTML from
 * style runs + word spans, the unified / split line layout, the chunk height index,
 * navigation targets, selection → rows, comment ranges, relative times, the syntax style
 * sheet. Contract: docs/dev/diffview.md ("Wire form", "The page"). Plain JS, no build step;
 * loaded before diff.js (window.DiffModel) and by the node tests (module.exports).
 */
(function (root) {
  "use strict";

  var ROW_KIND = 0;
  var ROW_OLD = 1;
  var ROW_NEW = 2;
  var ROW_HUNK = 3;
  var ROW_FLAGS = 4;
  var ROW_TEXT = 5;
  var ROW_RUNS = 6;
  var ROW_WORDS = 7;
  var FLAG_NO_EOL = 1;
  var FLAG_EOL_CHANGED = 2;
  var FLAG_GAP_ABOVE = 4; // a gap row: a hunk lies above it (lines can load downwards)
  var FLAG_GAP_BELOW = 8; // ... below it (lines can load upwards)
  var GAP_STEP = 10; // lines one click on a gap's arrow loads (core.diffdoc.EXPAND_STEP)
  var MAX_TEXT = 20000; // characters of one line put into the DOM (the rest: "…")

  // -- text ----------------------------------------------------------------------------------
  var ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  var ESC_RE = /[&<>"']/g;
  var ESC_TEST = /[&<>"']/;

  function esc(text) {
    var s = text == null ? "" : String(text);
    return ESC_TEST.test(s)
      ? s.replace(ESC_RE, function (c) {
          return ESC[c];
        })
      : s;
  }

  function int(v) {
    return typeof v === "number" && isFinite(v) ? Math.floor(v) : 0;
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  /** [[start, end, value], ...] sorted by start, clipped to [0, n], empty ones dropped. */
  function ranges(list, n, withValue) {
    var out = [];
    if (!list || !list.length) return out;
    var sorted = true;
    for (var i = 0; i < list.length; i++) {
      var r = list[i];
      if (!r || r.length < 2) continue;
      var s = clamp(int(r[0]), 0, n);
      var e = clamp(s + int(r[1]), 0, n);
      if (e <= s) continue;
      if (out.length && s < out[out.length - 1][0]) sorted = false;
      out.push([s, e, withValue ? Math.max(0, int(r[2])) : 0]);
    }
    if (!sorted) {
      out.sort(function (a, b) {
        return a[0] - b[0];
      });
    }
    return out;
  }

  /**
   * A row's code as HTML: escaped text, style runs as <span class="sN">, word spans as
   * class "w" (a segment inside both gets both classes). Offsets are UTF-16 code units.
   * Text past `maxLen` (default MAX_TEXT) is cut and marked with a "cut" span.
   */
  function codeHtml(text, runs, words, maxLen) {
    var full = text == null ? "" : String(text);
    var limit = maxLen || MAX_TEXT;
    var cut = full.length > limit;
    var s = cut ? full.slice(0, limit) : full;
    var n = s.length;
    var tail = cut ? '<span class="cut" title="' + (full.length - limit) + ' more characters">…</span>' : "";
    if (!n) return tail;
    var rs = ranges(runs, n, true);
    var ws = ranges(words, n, false);
    if (!rs.length && !ws.length) return esc(s) + tail;
    var cuts = [0, n];
    var i;
    for (i = 0; i < rs.length; i++) cuts.push(rs[i][0], rs[i][1]);
    for (i = 0; i < ws.length; i++) cuts.push(ws[i][0], ws[i][1]);
    cuts.sort(function (a, b) {
      return a - b;
    });
    var out = "";
    var ri = 0;
    var wi = 0;
    var prev = -1;
    var openCls = null; // class of the segment being collected (adjacent equal ones merge)
    var openFrom = 0;
    function flush(to) {
      if (openCls === null) return;
      var piece = esc(s.slice(openFrom, to));
      out += openCls ? '<span class="' + openCls + '">' + piece + "</span>" : piece;
    }
    for (i = 0; i < cuts.length - 1; i++) {
      var a = cuts[i];
      var b = cuts[i + 1];
      if (a === prev || a >= b) continue;
      prev = a;
      while (ri < rs.length && rs[ri][1] <= a) ri++;
      while (wi < ws.length && ws[wi][1] <= a) wi++;
      var cls = ri < rs.length && rs[ri][0] <= a ? "s" + rs[ri][2] : "";
      if (wi < ws.length && ws[wi][0] <= a) cls = cls ? cls + " w" : "w";
      if (cls !== openCls) {
        flush(a);
        openCls = cls;
        openFrom = a;
      }
    }
    flush(n);
    return out + tail;
  }

  /** Display columns of a line (tabs to the next stop of `tabSize`). */
  function cols(text, tabSize) {
    var s = text == null ? "" : String(text);
    if (s.indexOf("\t") < 0) return Math.min(s.length, MAX_TEXT + 1);
    var ts = tabSize > 0 ? tabSize : 4;
    var c = 0;
    var n = Math.min(s.length, MAX_TEXT);
    for (var i = 0; i < n; i++) c = s.charCodeAt(i) === 9 ? c + ts - (c % ts) : c + 1;
    return c;
  }

  // -- layout --------------------------------------------------------------------------------
  function isChange(row) {
    return !!row && (row[ROW_KIND] === "+" || row[ROW_KIND] === "-");
  }

  /** Split pairing when the doc has none: context (r, r), a change block's removed i with
   * added i, the rest with -1 — as core/diffdoc.py does. */
  function pairRows(rows) {
    var out = [];
    var i = 0;
    while (i < rows.length) {
      var k = rows[i][ROW_KIND];
      if (k !== "-" && k !== "+") {
        out.push([i, i]);
        i++;
        continue;
      }
      var dels = [];
      var adds = [];
      while (i < rows.length && rows[i][ROW_KIND] === "-") dels.push(i++);
      while (i < rows.length && rows[i][ROW_KIND] === "+") adds.push(i++);
      for (var j = 0; j < Math.max(dels.length, adds.length); j++) {
        out.push([j < dels.length ? dels[j] : -1, j < adds.length ? adds[j] : -1]);
      }
    }
    return out;
  }

  function validPairs(pairs, n) {
    if (!pairs || !pairs.length) return false;
    for (var i = 0; i < pairs.length; i++) {
      var p = pairs[i];
      if (!p || p.length < 2) return false;
      if (p[0] < -1 || p[0] >= n || p[1] < -1 || p[1] >= n) return false;
      if (p[0] < 0 && p[1] < 0) return false;
    }
    return true;
  }

  /**
   * The vertical lines of a layout. Unified: line = row. Split: line = a pair (left row |
   * -1, right row | -1) of doc.split. lineOf(row, side) / rowOf(line, side) map between
   * them; side "old" = left, "new" = right, null = either (right first).
   */
  function Layout(rows, split, mode) {
    this.rows = rows;
    this.mode = mode === "split" ? "split" : "unified";
    var n = rows.length;
    this.left = new Int32Array(n).fill(-1);
    this.right = new Int32Array(n).fill(-1);
    if (this.mode === "split") {
      this.pairs = validPairs(split, n) ? split : pairRows(rows);
      this.n = this.pairs.length;
      for (var p = 0; p < this.pairs.length; p++) {
        var l = this.pairs[p][0];
        var r = this.pairs[p][1];
        if (l >= 0 && this.left[l] < 0) this.left[l] = p;
        if (r >= 0 && this.right[r] < 0) this.right[r] = p;
      }
    } else {
      this.pairs = null;
      this.n = n;
    }
  }

  Layout.prototype.pair = function (line) {
    if (this.pairs) return this.pairs[line];
    return [line, line];
  };

  Layout.prototype.rowOf = function (line, side) {
    if (line < 0 || line >= this.n) return -1;
    if (!this.pairs) return line;
    var p = this.pairs[line];
    if (side === "old") return p[0];
    if (side === "new") return p[1];
    return p[1] >= 0 ? p[1] : p[0];
  };

  Layout.prototype.lineOf = function (row, side) {
    if (row == null || row < 0 || row >= this.rows.length) return -1;
    if (!this.pairs) return row;
    var l = this.left[row];
    var r = this.right[row];
    if (side === "old") return l >= 0 ? l : r;
    if (side === "new") return r >= 0 ? r : l;
    if (l < 0) return r;
    if (r < 0) return l;
    return Math.min(l, r);
  };

  /** Rows of lines a..b (either order) on `side` (null: both) → [first, last] or null. */
  Layout.prototype.rowsOf = function (a, b, side) {
    var lo = Math.max(0, Math.min(a, b));
    var hi = Math.min(this.n - 1, Math.max(a, b));
    if (hi < lo) return null;
    if (!this.pairs) return [lo, hi];
    var first = -1;
    var last = -1;
    var pass = side ? [side, null] : [null];
    for (var k = 0; k < pass.length && first < 0; k++) {
      for (var i = lo; i <= hi; i++) {
        var p = this.pairs[i];
        var cand = pass[k] === "old" ? [p[0]] : pass[k] === "new" ? [p[1]] : [p[0], p[1]];
        for (var j = 0; j < cand.length; j++) {
          var r = cand[j];
          if (r < 0) continue;
          if (first < 0 || r < first) first = r;
          if (r > last) last = r;
        }
      }
    }
    return first < 0 ? null : [first, last];
  };

  /** Line of a (side, line number) — `reveal`, keepPosition — or -1. */
  function rowOfNumber(rows, side, number) {
    var col = side === "old" ? ROW_OLD : ROW_NEW;
    var lo = 0;
    var hi = rows.length - 1;
    // numbers rise with the row index (gaps / the other side's rows have null): bisect on the
    // nearest numbered row, then scan the few rows around
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      var m = mid;
      while (m <= hi && rows[m][col] == null) m++;
      if (m > hi) {
        hi = mid - 1;
        continue;
      }
      var v = rows[m][col];
      if (v === number) return m;
      if (v < number) lo = m + 1;
      else hi = mid - 1;
    }
    return -1;
  }

  // -- chunk height index ----------------------------------------------------------------------
  function Heights(sizes) {
    this.h = sizes.slice();
    this.tops = new Float64Array(sizes.length + 1);
    this.dirty = 0;
  }

  Heights.prototype._fix = function () {
    if (this.dirty < 0) return;
    for (var i = this.dirty; i < this.h.length; i++) this.tops[i + 1] = this.tops[i] + this.h[i];
    this.dirty = -1;
  };

  Heights.prototype.set = function (i, v) {
    if (this.h[i] === v) return false;
    this.h[i] = v;
    if (this.dirty < 0 || i < this.dirty) this.dirty = i;
    return true;
  };

  Heights.prototype.top = function (i) {
    this._fix();
    return this.tops[i];
  };

  Heights.prototype.total = function () {
    this._fix();
    return this.tops[this.h.length];
  };

  /** The chunk at offset y (clamped). */
  Heights.prototype.find = function (y) {
    this._fix();
    var lo = 0;
    var hi = this.h.length - 1;
    if (hi < 0) return -1;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (this.tops[mid] <= y) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  };

  // -- navigation ------------------------------------------------------------------------------
  /** First row of every change block (a run of "-" / "+" rows). */
  function changeStarts(rows) {
    var out = [];
    for (var i = 0; i < rows.length; i++) {
      if (isChange(rows[i]) && !isChange(rows[i - 1])) out.push(i);
    }
    return out;
  }

  /** Index into sorted `lines` of the next (dir 1) / previous (dir -1) target from `cur`. */
  function navIndex(lines, cur, dir) {
    if (dir < 0) {
      for (var i = lines.length - 1; i >= 0; i--) if (lines[i] < cur) return i;
      return -1;
    }
    for (var j = 0; j < lines.length; j++) if (lines[j] > cur) return j;
    return -1;
  }

  function sortedUnique(list) {
    var s = list
      .filter(function (v) {
        return v >= 0;
      })
      .sort(function (a, b) {
        return a - b;
      });
    return s.filter(function (v, i) {
      return i === 0 || v !== s[i - 1];
    });
  }

  // -- comments --------------------------------------------------------------------------------
  function commentable(row, caps) {
    if (!row || !caps || !caps.comment || row[ROW_KIND] === "gap") return false;
    return !!caps.commentOutsideHunks || row[ROW_HUNK] != null;
  }

  /**
   * The comment range of a drag on "+" from line `start` to `cur` on `side`: it stops at the
   * first line that cannot be commented (no row on that side is skipped: a filler), and at a
   * hunk boundary unless caps.rangeAcrossHunks. → {startLine, endLine, startRow, endRow} or null.
   */
  function commentRange(layout, caps, start, cur, side) {
    var rows = layout.rows;
    var r0 = layout.rowOf(start, side);
    if (r0 < 0 || !commentable(rows[r0], caps)) return null;
    var hunk = rows[r0][ROW_HUNK];
    var step = cur >= start ? 1 : -1;
    var end = start;
    var endRow = r0;
    for (var l = start + step; step > 0 ? l <= cur : l >= cur; l += step) {
      var r = layout.rowOf(l, side);
      if (r < 0) continue; // a filler on this side
      var row = rows[r];
      if (!commentable(row, caps)) break;
      if (!caps.rangeAcrossHunks && row[ROW_HUNK] !== hunk) break;
      end = l;
      endRow = r;
    }
    if (step < 0) return { startLine: end, endLine: start, startRow: endRow, endRow: r0 };
    return { startLine: start, endLine: end, startRow: r0, endRow: endRow };
  }

  /** The new side's text of rows first..last (context + added), for a suggestion; null: none. */
  function suggestionLines(rows, first, last) {
    var out = [];
    for (var i = Math.max(0, first); i <= last && i < rows.length; i++) {
      var k = rows[i][ROW_KIND];
      if (k === " " || k === "+") out.push(rows[i][ROW_TEXT]);
    }
    return out.length ? out : null;
  }

  /** Text of lines a..b for copying: unified every row, split the side's (null: right, else left). */
  function linesText(layout, a, b, side) {
    var lo = Math.min(a, b);
    var hi = Math.max(a, b);
    var out = [];
    for (var l = lo; l <= hi; l++) {
      var r = layout.pairs ? layout.rowOf(l, side) : l;
      if (r < 0) continue;
      var row = layout.rows[r];
      if (row[ROW_KIND] === "gap") continue;
      out.push(row[ROW_TEXT]);
    }
    return out.join("\n");
  }

  // -- find ------------------------------------------------------------------------------------
  /** Lower-cased text with the same UTF-16 length (offsets must stay valid): characters
   * whose lower case is longer (e.g. "İ") are kept as they are. */
  function foldCase(s) {
    // "ς" (final sigma, what toLowerCase makes of a word-final "Σ") and "σ" are one letter
    var l = s.toLowerCase().replace(/ς/g, "σ");
    if (l.length === s.length) return l;
    var out = "";
    for (var i = 0; i < s.length; i++) {
      var c = s.charAt(i).toLowerCase();
      out += c.length === 1 ? (c === "ς" ? "σ" : c) : s.charAt(i);
    }
    return out;
  }

  /**
   * Plain substring search over the text of every row of the layout (the model, not the DOM,
   * so rows that are not rendered are searched too; gap rows hold no text). One pass, no
   * overlapping matches per row, only the first MAX_TEXT characters of a row (what the page
   * shows). Split layout: a context row is one match (side "both": shown on both sides), a
   * removed / added row one match on its side ("old" / "new"); unified: side "".
   * → {list: [[line, row, start, side], ...] in line order, truncated}.
   */
  function findMatches(layout, query, caseSensitive, limit) {
    var list = [];
    var q = query == null ? "" : String(query);
    var max = limit > 0 ? limit : 100000;
    var truncated = false;
    if (!q) return { list: list, truncated: false };
    if (!caseSensitive) q = foldCase(q);
    var rows = layout.rows;
    function scan(line, r, side) {
      var row = rows[r];
      if (!row || row[ROW_KIND] === "gap") return;
      var text = row[ROW_TEXT];
      if (text == null) return;
      text = String(text);
      if (text.length > MAX_TEXT) text = text.slice(0, MAX_TEXT);
      if (!caseSensitive) text = foldCase(text);
      var at = text.indexOf(q);
      while (at >= 0) {
        if (list.length >= max) {
          truncated = true; // a match is really left out
          return;
        }
        list.push([line, r, at, side]);
        at = text.indexOf(q, at + q.length);
      }
    }
    for (var line = 0; line < layout.n && !truncated; line++) {
      if (!layout.pairs) {
        scan(line, line, "");
        continue;
      }
      var p = layout.pairs[line];
      if (p[0] === p[1]) scan(line, p[0], "both");
      else {
        if (p[0] >= 0) scan(line, p[0], "old");
        if (p[1] >= 0) scan(line, p[1], "new");
      }
    }
    return { list: list, truncated: truncated };
  }

  /** Index of the first match on line `line` or below (wraps to 0); -1 without matches. */
  function matchFrom(list, line) {
    if (!list.length) return -1;
    var lo = 0;
    var hi = list.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (list[mid][0] < line) lo = mid + 1;
      else hi = mid;
    }
    return lo < list.length ? lo : 0;
  }

  // -- times -----------------------------------------------------------------------------------
  function relTime(iso, nowMs) {
    var t = Date.parse(iso);
    if (!isFinite(t)) return "";
    var s = Math.round(((nowMs == null ? Date.now() : nowMs) - t) / 1000);
    if (s < 45) return "just now";
    if (s < 90) return "a minute ago";
    var m = Math.round(s / 60);
    if (m < 45) return m + " minutes ago";
    if (m < 90) return "an hour ago";
    var h = Math.round(m / 60);
    if (h < 22) return h + " hours ago";
    if (h < 36) return "yesterday";
    var d = Math.round(h / 24);
    if (d < 30) return d + " days ago";
    return "on " + new Date(t).toISOString().slice(0, 10);
  }

  // -- syntax styles ---------------------------------------------------------------------------
  var COLOR = /^(#[0-9a-fA-F]{3,8}|rgba?\(\s*[0-9.]+%?\s*,\s*[0-9.]+%?\s*,\s*[0-9.]+%?\s*(,\s*[0-9.]+%?\s*)?\))$/;

  /** `.sN {…}` rules for the doc's `styles` (only well-formed colours get through). */
  function styleSheet(styles) {
    var out = [];
    (styles || []).forEach(function (st, i) {
      if (!st || typeof st !== "object") return;
      var decl = [];
      if (typeof st.fg === "string" && COLOR.test(st.fg)) decl.push("color:" + st.fg);
      if (typeof st.bg === "string" && COLOR.test(st.bg)) decl.push("background-color:" + st.bg);
      if (st.bold) decl.push("font-weight:bold");
      if (st.italic) decl.push("font-style:italic");
      if (st.underline) decl.push("text-decoration:underline");
      if (decl.length) out.push(".s" + i + "{" + decl.join(";") + "}");
    });
    return out.join("\n");
  }

  var api = {
    ROW_KIND: ROW_KIND,
    ROW_OLD: ROW_OLD,
    ROW_NEW: ROW_NEW,
    ROW_HUNK: ROW_HUNK,
    ROW_FLAGS: ROW_FLAGS,
    ROW_TEXT: ROW_TEXT,
    ROW_RUNS: ROW_RUNS,
    ROW_WORDS: ROW_WORDS,
    FLAG_NO_EOL: FLAG_NO_EOL,
    FLAG_EOL_CHANGED: FLAG_EOL_CHANGED,
    FLAG_GAP_ABOVE: FLAG_GAP_ABOVE,
    FLAG_GAP_BELOW: FLAG_GAP_BELOW,
    GAP_STEP: GAP_STEP,
    MAX_TEXT: MAX_TEXT,
    esc: esc,
    codeHtml: codeHtml,
    cols: cols,
    isChange: isChange,
    pairRows: pairRows,
    Layout: Layout,
    rowOfNumber: rowOfNumber,
    Heights: Heights,
    changeStarts: changeStarts,
    navIndex: navIndex,
    sortedUnique: sortedUnique,
    commentable: commentable,
    commentRange: commentRange,
    suggestionLines: suggestionLines,
    linesText: linesText,
    findMatches: findMatches,
    matchFrom: matchFrom,
    relTime: relTime,
    styleSheet: styleSheet,
  };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DiffModel = api;
})(typeof window !== "undefined" ? window : this);
