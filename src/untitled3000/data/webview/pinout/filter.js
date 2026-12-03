/*
 * Untitled 3000 — the Pinout page's pure row filter (no DOM; docs/dev/micropython.md,
 * "Pinout pane"). Loaded before pinout.js (window.PinoutFilter) and by the node test
 * (module.exports).
 *
 * filter = {text, used, free, caps: ["adc", ...]}; row = a row of the model built by
 * core/mpy_pinout.py (gpio, search, has, used, free).
 *  - text: whitespace-separated tokens, all must match; a number (or "gpio12") is the GPIO
 *    number exactly, anything else is a substring of row.search (capabilities, tags, names)
 *  - used / free: only rows used in the file / free and safe
 *  - caps: the row must have every listed capability filter
 */
(function (root) {
  "use strict";

  function tokenMatches(row, token) {
    var m = /^(?:gpio)?(\d+)$/.exec(token);
    if (m) return row.gpio === parseInt(m[1], 10);
    return String(row.search || "").indexOf(token) >= 0;
  }

  function matches(row, filter) {
    var f = filter || {};
    if (f.used && !row.used) return false;
    if (f.free && !row.free) return false;
    var caps = f.caps || [];
    var has = row.has || [];
    for (var i = 0; i < caps.length; i++) {
      if (has.indexOf(caps[i]) < 0) return false;
    }
    var tokens = String(f.text || "")
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    for (var j = 0; j < tokens.length; j++) {
      if (!tokenMatches(row, tokens[j])) return false;
    }
    return true;
  }

  function filterRows(rows, filter) {
    return (rows || []).filter(function (r) {
      return matches(r, filter);
    });
  }

  var api = { matches: matches, filterRows: filterRows };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PinoutFilter = api;
})(typeof window !== "undefined" ? window : this);
